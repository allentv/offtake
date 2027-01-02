"""add-ha-control-plane task 8.1: the seven spec'd flows, two processes, one store.

One ``shared_root``, one sequential walk: every flow is started in one
control-plane process and completed by the other (parent = this
interpreter, children = ``run_in_process``), so each delta scenario is
asserted when the "other" process serves the step — login (session,
throttle, OIDC), dev-proxy (device grant), prod-apply (approval
decision), audit (append + verify), develop (per-identity serialization).
The module fixture shadows conftest's auth bypass so the real guard runs
against the shared store; children have no fixtures and inherit the store
root, role posture, audit location, and develop stub environment.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_audit_two_process import _emit
from test_develop_executor import _stub
from test_develop_lease import CHILD, WAREHOUSE_SHOW, _seq
from test_ha_grants_approvals import apply_decision_script, decide_request_script
from test_ha_sessions import (
    CLIENT,
    PASSWORD,
    _oidc_callback_script,
    _oidc_env,
    _session_probe,
    _start_authorize,
    _stub_discovery,
    _throttle_probe,
    cookie_of,
    login,
    verifier,
)
from two_process import run_in_process

from offtake import (
    approvals,
    audit,
    auth,
    cli,
    develop,
    develop_lease,
    deviceauth,
    documents,
    grants,
    oidc,
    rbac,
)
from offtake.webapi import route_request

_DEVICE_ID = "dev-e2e-1"
_PRIVATE_PEM, PUBLIC_PEM = deviceauth.generate_keypair()

# Process B's one-event audit append (the slice's CHILD, single emit).
_AUDIT_CHILD = (
    "import json\n"
    "from offtake import audit\n"
    "audit.emit(identity='child', actor_type='human', action='run.trigger', "
    "target='job:nightly', outcome='success', detail={'run_id': 'e2e-child'})\n"
    "print(json.dumps({'emitted': 1}))\n"
)


@pytest.fixture(autouse=True)
def _authenticated_by_default(shared_root: Path) -> None:
    """Shadow conftest's stub so the real guard runs; every record this
    process writes lives under the shared root children inherit."""
    oidc._DISCOVERY_CACHE.clear()
    oidc._JWKS_CACHE.clear()


@pytest.fixture
def password_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier())


def _develop_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Develop posture for this process (the lease slice's ``_env`` body);
    children inherit it as environment variables."""
    develop.reset_bounds()
    project = tmp_path / "project"
    project.mkdir()
    scratch_root = tmp_path / "scratchroot"
    scratch_root.mkdir()
    warehouse_dir = tmp_path / "warehouses"
    warehouse_dir.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))
    monkeypatch.setenv("OFFTAKE_DUCKDB_PATH", str(tmp_path / "warehouse" / "offtake.duckdb"))
    monkeypatch.setenv(develop.DEVELOP_ROOT_ENV, str(scratch_root))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "spawn_log.jsonl"))
    monkeypatch.setenv("STUB_SEQ", str(tmp_path / "seq.log"))
    monkeypatch.setenv("STUB_WAREHOUSE", str(warehouse_dir))
    monkeypatch.delenv("OFFTAKE_DEVELOP_SLOTS", raising=False)
    monkeypatch.delenv("OFFTAKE_DEV_USER", raising=False)
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, WAREHOUSE_SHOW))
    monkeypatch.setenv("STUB_DBT", develop.DBT)  # children cannot see monkeypatched attrs


def test_ha_end_to_end_walks_every_flow_across_processes(
    shared_root: Path,
    password_account: None,
    jobs_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # --- 1. sign-in through A; the session is honored through B (login delta:
    # "Session honored by any control-plane process").
    status, payload = login()
    assert status == 200
    cookie = cookie_of(payload)
    assert run_in_process(_session_probe(cookie)) == {
        "status": 200,
        "payload": {"subject": "dev", "method": "password", "roles": []},
    }

    # --- 2. failures spread A then B reach the limit exactly once (B's own
    # valid attempt is already refused); the cool-down then refuses A too
    # (login delta: "Attempt limit counts across control-plane processes").
    for _ in range(3):
        status, payload = login(password="wrong")
        assert (status, payload["error"]["code"]) == (401, "invalid_credentials")
    assert run_in_process(_throttle_probe(failed=2, final_password=PASSWORD)) == [
        "invalid_credentials",
        "invalid_credentials",
        "throttled",
    ]
    status, payload = login()
    assert (status, payload["error"]["code"]) == (429, "throttled")
    record = documents.get(shared_root, auth._failure_key(CLIENT, "dev"))
    assert record is not None
    assert record["blocked_until"] > time.time()

    # --- 3. authorize through A, provider callback through B, and A honors
    # the session B established (login delta: "Callback served by another
    # control-plane process").
    _oidc_env(monkeypatch)
    _stub_discovery(monkeypatch)
    state, nonce = _start_authorize(next_url="%2Fruns%2F7")
    outcome = run_in_process(_oidc_callback_script(state, nonce))[0]
    assert outcome["redirect"] == "/runs/7"
    assert outcome["token"]
    oidc_cookie = f"{auth.COOKIE_NAME}={outcome['token']}"
    assert route_request("GET", "/api/auth/session", cookie=oidc_cookie) == (
        200,
        {"subject": "alice@example.com", "method": "oidc", "roles": []},
    )

    # --- 4. pending registration created through A, poll + approve served by
    # B; the grant binds device_id and the public key and a signature against
    # it is served (dev-proxy delta: "Approval served by another control-plane
    # process", "Successful registration").
    body = json.dumps(
        {"device_id": _DEVICE_ID, "public_key": PUBLIC_PEM, "label": "laptop"}
    ).encode()
    status, payload = route_request(
        "POST", "/api/auth/device-requests", body=body, client="10.9.9.9"
    )
    assert status == 200
    request_id = payload["request_id"]
    result = run_in_process(decide_request_script(request_id, "approve"))
    assert result["poll_status"] == 200
    assert result["poll"]["status"] == "pending"
    assert (result["status"], result["payload"]["status"]) == (200, "approved")
    grant = grants.active(_DEVICE_ID)
    assert grant is not None
    assert (grant["subject"], grant["public_key"]) == ("alice", PUBLIC_PEM)
    rbac.set_role("alice", "developer")  # GET /api/jobs declares `read`
    headers = deviceauth.sign_request("GET", "/api/jobs", None, _DEVICE_ID, _PRIVATE_PEM)
    status, _payload = route_request("GET", "/api/jobs", headers=headers, jobs_file=jobs_file)
    assert status == 200

    # --- 5. a pending approval decided through B records the decision; the
    # second decision through A is the 409 already_decided envelope and the
    # record is unchanged (prod-apply delta: "Concurrent decisions across
    # control-plane processes", "Double decision").
    run_id = "ship__e2e"
    approvals.create(run_id, "ship", "alice", root=shared_root)
    result = run_in_process(apply_decision_script(run_id, "approve", None, None))
    assert (result["status"], result["payload"]["status"]) == (200, "approved")
    token = auth.create_session("test", "password")
    status, payload = route_request(
        "POST", f"/api/apply-requests/{run_id}/reject", cookie=f"{auth.COOKIE_NAME}={token}"
    )
    assert (status, payload["error"]["code"]) == (409, "already_decided")
    record = approvals.read(run_id, root=shared_root)
    assert record is not None
    assert record["status"] == "approved"
    assert record["approver"] == "test"

    # --- 6. one append in each process, then `offtake audit verify` exits 0
    # (audit delta: "A trail appended by several processes verifies clean").
    _emit("parent", "e2e-parent")
    assert run_in_process(_AUDIT_CHILD) == {"emitted": 1}
    events, _ = audit.query(limit=500)
    assert {"parent", "child"} <= {event["actor"]["identity"] for event in events}
    assert cli.main(["audit", "verify"]) == cli.EXIT_OK
    assert "event(s) verified" in capsys.readouterr().out

    # --- 7. one identity's previews through A and B serialize through the
    # store lease — no warehouse single-writer overlap, both ok (develop
    # delta: "Same user, previews on different control-plane processes").
    _develop_env(monkeypatch, tmp_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        child = pool.submit(run_in_process, CHILD, timeout=120, SUBJECT="alice")
        status, payload = develop.handle("preview", b'{"select": "m1"}', "alice")
        child_result = child.result(timeout=120)
    assert (status, payload["ok"]) == (200, True)
    assert (child_result["status"], child_result["ok"]) == (200, True)
    assert _seq(tmp_path) == ["enter", "exit", "enter", "exit"]
    assert documents.get(shared_root, f"{develop_lease.LEASE_DIR}/alice.json") is None
