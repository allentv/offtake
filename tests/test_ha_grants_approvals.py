"""add-ha-control-plane tasks 3.1 / 4.1 / 7.2: shared state across processes.

Two interpreters over one filesystem store (``shared_root`` +
``run_in_process``): a device registration created through one
control-plane process is polled, approved, denied and expired through the
other (dev-proxy delta — "Approval served by another control-plane
process"); concurrent approval decisions on different processes yield
exactly one 200 with the decision recorded and one 409
``already_decided``, with the sequential double-decision, unknown-run
404, run-not-awaiting 409 and 405 envelopes unchanged (prod-apply
delta); and a revoke in one process survives a concurrent write in the
other while the signature guard rejects the revoked grant through either
process (control-plane-state delta, task 7.2).

Children have no fixtures: they log in for real (``auth.create_session``
is process-local and the child both creates and uses its own session),
and role posture arrives through the inherited environment.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from two_process import run_in_process

from offtake import approvals, deviceauth, documents, grants

_DEVICE_ID = "dev-ha-1"
_OTHER_DEVICE_ID = "dev-ha-2"
_PRIVATE_PEM, PUBLIC_PEM = deviceauth.generate_keypair()
_OTHER_PUBLIC_PEM = deviceauth.generate_keypair()[1]

ENVELOPE_KEYS = {"error"}


def grant_record(device_id: str, public_key: str, subject: str = "alice") -> dict:
    return {
        "device_id": device_id,
        "public_key": public_key,
        "subject": subject,
        "label": "laptop",
        "created_at": grants.now_iso(),
        "revoked": False,
    }


def age_pending(request_id: str, age_s: float) -> None:
    """Rewrite one pending record's clock (the store-level stand-in for time passing)."""
    location = grants._pending_location(request_id)
    assert location is not None
    root, key = location
    stored = documents.get(root, key)
    assert stored is not None
    stored["created_epoch"] = time.time() - age_s
    documents.put(root, key, stored)


# --- children: the device-request flow through the route --------------------


def create_request_script(device_id: str, public_key: str) -> str:
    return (
        "import json\n"
        "from offtake.webapi import route_request\n"
        f"body = json.dumps({{'device_id': {device_id!r}, 'public_key': {public_key!r},"
        " 'label': 'laptop'}).encode()\n"
        "status, payload = route_request('POST', '/api/auth/device-requests', "
        "body=body, client='10.9.9.9')\n"
        "print(json.dumps({'status': status, **payload}))\n"
    )


def decide_request_script(request_id: str, action: str) -> str:
    """Poll the registration, then approve/deny it with a real session."""
    return (
        "import json\n"
        "from offtake import auth\n"
        "from offtake.webapi import route_request\n"
        f"rid = {request_id!r}\n"
        "poll_status, poll = route_request('GET', f'/api/auth/device-requests/{rid}')\n"
        "token = auth.create_session('alice', 'password')\n"
        "cookie = f'{auth.COOKIE_NAME}={token}'\n"
        f"status, payload = route_request('POST', f'/api/auth/device-requests/{{rid}}/{action}', "
        "cookie=cookie)\n"
        "print(json.dumps({'poll_status': poll_status, 'poll': poll, "
        "'status': status, 'payload': payload}))\n"
    )


def test_registration_created_in_one_process_is_approved_in_another(shared_root) -> None:
    created = run_in_process(create_request_script(_DEVICE_ID, PUBLIC_PEM))
    assert created["status"] == 200
    request_id = created["request_id"]

    result = run_in_process(decide_request_script(request_id, "approve"))
    assert result["poll_status"] == 200
    assert result["poll"]["status"] == "pending"  # poll served by the other process
    assert result["status"] == 200
    assert result["payload"]["status"] == "approved"
    assert result["payload"]["subject"] == "alice"

    grant = grants.active(_DEVICE_ID)  # this process sees the completed grant
    assert grant is not None
    assert grant["subject"] == "alice"
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["status"] == "approved"


def test_denial_through_another_process_leaves_no_grant(shared_root) -> None:
    created = run_in_process(create_request_script(_DEVICE_ID, PUBLIC_PEM))
    request_id = created["request_id"]

    result = run_in_process(decide_request_script(request_id, "deny"))
    assert result["poll_status"] == 200
    assert result["poll"]["status"] == "pending"
    assert result["status"] == 200
    assert result["payload"] == {"status": "denied", "device_id": _DEVICE_ID}
    assert grants.load() == {}  # denial leaves no grant
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["status"] == "denied"


def test_expiry_is_enforced_through_either_process(shared_root) -> None:
    created = run_in_process(create_request_script(_DEVICE_ID, PUBLIC_PEM))
    request_id = created["request_id"]
    age_pending(request_id, grants.PENDING_TTL_S + 1)  # TTL lapses

    result = run_in_process(decide_request_script(request_id, "approve"))
    assert result["poll_status"] == 200
    assert result["poll"]["status"] == "expired"
    assert result["status"] == 409
    assert result["payload"]["error"]["code"] == "already_decided"
    # A late decision is refused in this process too, and no grant exists.
    assert grants.pending_decide(request_id, "approved", "alice") is None
    assert grants.load() == {}


# --- children: approval decisions (prod-apply delta) ------------------------


def apply_decision_script(run_id: str, action: str, ready: Path | None, go: Path | None) -> str:
    """One admin decision on ``run_id``; optionally synchronized on a go-file.

    ``find_run`` is stubbed to a live run (the Airflow seam no test child
    can reach), roles arrive from the inherited env-seeded store, and the
    session is created for real in this child.
    """
    barrier = (
        f"ready = Path({str(ready)!r})\n"
        f"go = Path({str(go)!r})\n"
        "ready.touch()\n"
        "while not go.exists():\n"
        "    time.sleep(0.01)\n"
        if ready is not None and go is not None
        else ""
    )
    return (
        "import json, time\n"
        "from pathlib import Path\n"
        "from offtake import auth\n"
        "import offtake.webapi.runs as runs\n"
        "runs.find_run = lambda run_id, *a, **k: {'dag_run_id': run_id, 'state': 'running'}\n"
        "from offtake.webapi import route_request\n"
        + barrier
        + "token = auth.create_session('test', 'password')\n"
        "cookie = f'{auth.COOKIE_NAME}={token}'\n"
        f"status, payload = route_request('POST', '/api/apply-requests/{run_id}/{action}', "
        "cookie=cookie)\n"
        "print(json.dumps({'status': status, 'payload': payload}))\n"
    )


def concurrent_decisions(run_id: str, tmp_path: Path) -> dict[str, dict]:
    """Both decisions start behind one go-file, issued from two interpreters."""
    go = tmp_path / "go"
    ready = {action: tmp_path / f"ready-{action}" for action in ("approve", "reject")}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            action: pool.submit(
                run_in_process, apply_decision_script(run_id, action, ready[action], go)
            )
            for action in ("approve", "reject")
        }
        try:
            deadline = time.time() + 30
            while not all(path.exists() for path in ready.values()):
                assert time.time() < deadline, "decision children never became ready"
                time.sleep(0.02)
        finally:
            go.touch()  # release every waiter, even on a timeout
        return {action: future.result() for action, future in futures.items()}


def test_concurrent_decisions_across_processes_have_exactly_one_winner(
    shared_root, tmp_path: Path
) -> None:
    run_id = "ship__ha1"
    approvals.create(run_id, "ship", "alice", root=shared_root)

    results = concurrent_decisions(run_id, tmp_path)
    assert sorted(result["status"] for result in results.values()) == [200, 409], results
    winner = next(action for action, result in results.items() if result["status"] == 200)
    loser = "reject" if winner == "approve" else "approve"
    expected = "approved" if winner == "approve" else "rejected"
    assert results[winner]["payload"]["status"] == expected  # the decision is recorded
    assert set(results[loser]["payload"]) == ENVELOPE_KEYS
    assert results[loser]["payload"]["error"]["code"] == "already_decided"

    record = approvals.read(run_id, root=shared_root)
    assert record is not None
    assert record["status"] == expected
    assert record["approver"] == "test"

    # Sequential double-decision through the other process: unchanged 409,
    # recorded decision untouched.
    again = run_in_process(apply_decision_script(run_id, winner, None, None))
    assert again["status"] == 409
    assert again["payload"]["error"]["code"] == "already_decided"
    assert approvals.read(run_id, root=shared_root) == record


def unchanged_envelopes_script(run_id: str) -> str:
    """404 unknown run, 405 wrong method, 409 run-not-awaiting — from the other process."""
    return (
        "import json\n"
        "from offtake import auth\n"
        "import offtake.webapi.runs as runs\n"
        "runs.find_run = lambda run_id, *a, **k: {'dag_run_id': run_id, 'state': 'success'}\n"
        "from offtake.webapi import route_request\n"
        "token = auth.create_session('test', 'password')\n"
        "cookie = f'{auth.COOKIE_NAME}={token}'\n"
        "ghost = route_request('POST', '/api/apply-requests/ghost-run/approve', cookie=cookie)\n"
        f"method = route_request('GET', '/api/apply-requests/{run_id}/approve', cookie=cookie)\n"
        f"terminal = route_request('POST', '/api/apply-requests/{run_id}/approve', cookie=cookie)\n"
        "print(json.dumps({'ghost': ghost, 'method': method, 'terminal': terminal}))\n"
    )


def test_error_envelopes_are_unchanged_through_the_other_process(shared_root) -> None:
    run_id = "ship__ha2"
    approvals.create(run_id, "ship", "alice", root=shared_root)

    result = run_in_process(unchanged_envelopes_script(run_id))
    ghost_status, ghost = result["ghost"]
    assert (ghost_status, ghost["error"]["code"]) == (404, "not_found")
    method_status, method = result["method"]
    assert (method_status, method["error"]["code"]) == (405, "method_not_allowed")
    terminal_status, terminal = result["terminal"]
    assert (terminal_status, terminal["error"]["code"]) == (409, "run_not_awaiting")

    record = approvals.read(run_id, root=shared_root)
    assert record is not None
    assert record["status"] == "pending"


# --- children: grant mutations (task 7.2) -----------------------------------


def revoke_then_sign_script(device_id: str, private_pem: str, go: Path) -> str:
    """Revoke in this process, then prove the signature guard rejects immediately."""
    return (
        "import json, time\n"
        "from pathlib import Path\n"
        "from offtake import deviceauth, grants\n"
        "from offtake.webapi import route_request\n"
        f"go = Path({str(go)!r})\n"
        "while not go.exists():\n"
        "    time.sleep(0.01)\n"
        f"revoked = grants.revoke({device_id!r})\n"
        "headers = deviceauth.sign_request('GET', '/api/jobs', None, "
        f"{device_id!r}, {private_pem!r})\n"
        "status, payload = route_request('GET', '/api/jobs', headers=headers)\n"
        "print(json.dumps({'revoked': revoked, 'sign_status': status, 'sign': payload}))\n"
    )


def put_then_sign_script(
    device_id: str, public_key: str, private_pem: str, revokes: str, go: Path
) -> str:
    """Hammer a concurrent put of another grant, wait for the revoke to land,
    then prove the signature guard rejects through THIS process too."""
    return (
        "import json, time\n"
        "from pathlib import Path\n"
        "from offtake import deviceauth, grants\n"
        "from offtake.webapi import route_request\n"
        f"go = Path({str(go)!r})\n"
        "while not go.exists():\n"
        "    time.sleep(0.01)\n"
        "for i in range(20):\n"
        "    record = {**__BASE__, 'label': f'laptop-{i}'}\n"
        "    grants.put(record)\n"
        "deadline = time.time() + 10\n"
        f"while grants.active({revokes!r}) is not None:\n"
        "    assert time.time() < deadline, 'revoke never became visible'\n"
        "    time.sleep(0.01)\n"
        "headers = deviceauth.sign_request('GET', '/api/jobs', None, "
        f"{revokes!r}, {private_pem!r})\n"
        "status, payload = route_request('GET', '/api/jobs', headers=headers)\n"
        "print(json.dumps({'sign_status': status, 'sign': payload}))\n"
    ).replace(
        "__BASE__",
        repr(
            {
                "device_id": device_id,
                "public_key": public_key,
                "subject": "bob",
                "created_at": "2026-12-31T10:00:00+00:00",
                "revoked": False,
            }
        ),
    )


def test_a_revoke_survives_a_concurrent_write_and_blocks_signatures(
    shared_root, tmp_path: Path
) -> None:
    grants.put(grant_record(_DEVICE_ID, PUBLIC_PEM))
    assert grants.active(_DEVICE_ID) is not None

    go = tmp_path / "go"
    with ThreadPoolExecutor(max_workers=2) as pool:
        revoke_future = pool.submit(
            run_in_process, revoke_then_sign_script(_DEVICE_ID, _PRIVATE_PEM, go)
        )
        put_future = pool.submit(
            run_in_process,
            put_then_sign_script(
                _OTHER_DEVICE_ID, _OTHER_PUBLIC_PEM, _PRIVATE_PEM, _DEVICE_ID, go
            ),
        )
        go.touch()
        revoke_result = revoke_future.result()
        put_result = put_future.result()

    # The revoked grant is rejected through either process.
    assert revoke_result["sign_status"] == 401
    assert revoke_result["sign"]["error"]["code"] == "unauthorized"
    assert "unknown or revoked" in revoke_result["sign"]["error"]["message"]
    assert put_result["sign_status"] == 401
    assert "unknown or revoked" in put_result["sign"]["error"]["message"]

    # Neither write was lost: the revoke stands and the concurrent put landed.
    revoked = grants.get(_DEVICE_ID)
    assert revoked is not None
    assert revoked["revoked"] is True
    assert grants.active(_DEVICE_ID) is None
    other = grants.get(_OTHER_DEVICE_ID)
    assert other is not None
    assert other["subject"] == "bob"
