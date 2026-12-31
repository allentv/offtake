"""Approval gate trigger path + decision API (add-prod-apply-approval).

In-process ``route_request`` tests: the trigger allocates the run id and
persists the record before triggering (task 2.2), and the decision routes
serve the spec's envelopes (tasks 4.1–4.4) with the chip overlay (5.1).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from offtake import approvals, webapi
from offtake.webapi import route_request

EXEMPT_JOBS = """\
version: 1
project: offtake_sample
jobs:
  - name: nightly
    schedule: "0 3 * * *"
    target: dev
  - name: ship
    target: prod
    apply: true
  - name: free-for-all
    target: prod
    apply: true
    approval_exempt: true
"""


@pytest.fixture()
def exempt_jobs_file(tmp_path: Path) -> Path:
    path = tmp_path / "offtake.jobs.yml"
    path.write_text(EXEMPT_JOBS)
    return path


def _install_adapter(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Replace the adapter; records each trigger call's kwargs."""
    calls: list[dict] = []

    class FakeAdapter:
        def trigger(self, job_name, overrides=None, run_id=None):
            calls.append({"job": job_name, "run_id": run_id})
            return run_id or f"{job_name}__20261231T120000000000"

    monkeypatch.setattr(webapi.runs, "AirflowAdapter", FakeAdapter)
    return calls


# --- task 2.2: the four trigger cases ---------------------------------------


def test_gated_apply_trigger_pends_with_a_requester_record(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, tmp_path: Path
) -> None:
    calls = _install_adapter(monkeypatch)
    status, payload = route_request(
        "POST", "/api/jobs/ship/run", jobs_file=jobs_file, mount=tmp_path
    )

    assert status == 200
    assert payload["approval"] == "pending"
    run_id = payload["run_id"]
    assert calls == [{"job": "ship", "run_id": run_id}]  # id allocated before trigger
    record = approvals.read(run_id, mount=tmp_path)
    assert record is not None
    assert record["status"] == "pending"
    assert record["job"] == "ship"
    assert record["requester"] == "test"  # authenticated principal


def test_non_apply_trigger_returns_the_unchanged_shape_and_no_record(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, tmp_path: Path
) -> None:
    calls = _install_adapter(monkeypatch)
    status, payload = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, mount=tmp_path
    )

    assert status == 200
    assert payload == {"run_id": "nightly__20261231T120000000000"}
    assert calls[0]["run_id"] is None  # adapter allocated its own id
    assert approvals.list_records(mount=tmp_path) == []


def test_approval_exempt_trigger_runs_ungated(
    monkeypatch: pytest.MonkeyPatch, exempt_jobs_file: Path, tmp_path: Path
) -> None:
    calls = _install_adapter(monkeypatch)
    status, payload = route_request(
        "POST", "/api/jobs/free-for-all/run", jobs_file=exempt_jobs_file, mount=tmp_path
    )

    assert status == 200
    assert payload == {"run_id": "free-for-all__20261231T120000000000"}
    assert calls[0]["run_id"] is None
    assert approvals.list_records(mount=tmp_path) == []


def test_rerun_of_gated_apply_requests_fresh_approval(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, tmp_path: Path
) -> None:
    _install_adapter(monkeypatch)
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_id": "ship"})

    status, payload = route_request(
        "POST", "/api/runs/ship__old/rerun", jobs_file=jobs_file, mount=tmp_path
    )

    assert status == 200
    assert payload["approval"] == "pending"
    record = approvals.read(payload["run_id"], mount=tmp_path)
    assert record is not None
    assert record["requester"] == "test"
    assert payload["run_id"] != "ship__old"


def test_rerun_of_non_apply_run_returns_the_unchanged_shape(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, tmp_path: Path
) -> None:
    _install_adapter(monkeypatch)
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_id": "nightly"})

    status, payload = route_request(
        "POST", "/api/runs/nightly__old/rerun", jobs_file=jobs_file, mount=tmp_path
    )

    assert status == 200
    assert payload == {"run_id": "nightly__20261231T120000000000"}
    assert approvals.list_records(mount=tmp_path) == []


# --- tasks 4.1–4.4: the decision API ---------------------------------------


def _record(mount: Path, run_id: str = "ship__r1", requester: str = "alice") -> dict:
    return approvals.create(run_id, "ship", requester, mount=mount)


def _stub_run(monkeypatch: pytest.MonkeyPatch, state: str = "running") -> None:
    monkeypatch.setattr(
        webapi.runs, "find_run", lambda run_id, *a, **k: {"dag_run_id": run_id, "state": state}
    )


def _stub_history(monkeypatch: pytest.MonkeyPatch, run_ids: list[str]) -> None:
    monkeypatch.setattr(
        webapi.runs,
        "list_runs",
        lambda *a, **k: [{"dag_run_id": run_id, "state": "running"} for run_id in run_ids],
    )


def test_list_returns_pending_requests_in_the_spec_shape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _record(tmp_path)
    _stub_history(monkeypatch, ["ship__r1"])

    status, payload = route_request("GET", "/api/apply-requests", mount=tmp_path)

    assert status == 200
    assert [r["run_id"] for r in payload["apply_requests"]] == ["ship__r1"]
    listed = payload["apply_requests"][0]
    for key in ("run_id", "job", "status", "requester", "requested_at"):
        assert listed[key] == record[key]


def test_list_filters_by_status_and_defaults_to_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, "ship__r1")
    _record(tmp_path, "ship__r2")
    approvals.decide("ship__r2", "approved", "admin", mount=tmp_path)
    _stub_history(monkeypatch, ["ship__r1", "ship__r2"])

    status, payload = route_request("GET", "/api/apply-requests", mount=tmp_path)
    assert status == 200
    assert [r["run_id"] for r in payload["apply_requests"]] == ["ship__r1"]

    status, payload = route_request("GET", "/api/apply-requests?status=all", mount=tmp_path)
    assert status == 200
    assert [r["run_id"] for r in payload["apply_requests"]] == ["ship__r1", "ship__r2"]

    status, payload = route_request("GET", "/api/apply-requests?status=approved", mount=tmp_path)
    assert status == 200
    assert [r["run_id"] for r in payload["apply_requests"]] == ["ship__r2"]


def test_list_drops_records_whose_run_no_longer_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, "ship__r1")
    _stub_history(monkeypatch, [])  # run cleared from orchestrator history

    status, payload = route_request("GET", "/api/apply-requests", mount=tmp_path)

    assert status == 200
    assert payload == {"apply_requests": []}


def test_list_rejects_an_unknown_status_filter(tmp_path: Path) -> None:
    status, payload = route_request("GET", "/api/apply-requests?status=maybe", mount=tmp_path)
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"


def test_approve_unknown_request_is_404(tmp_path: Path) -> None:
    status, payload = route_request(
        "POST", "/api/apply-requests/ghost/approve", mount=tmp_path
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_decision_routes_reject_the_wrong_method(tmp_path: Path) -> None:
    _record(tmp_path)
    status, payload = route_request(
        "GET", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )
    assert (status, payload["error"]["code"]) == (405, "method_not_allowed")

    status, payload = route_request("POST", "/api/apply-requests", mount=tmp_path)
    assert (status, payload["error"]["code"]) == (405, "method_not_allowed")


def test_deciding_an_already_decided_request_is_409(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path)
    approvals.decide("ship__r1", "approved", "admin", mount=tmp_path)
    _stub_run(monkeypatch)

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/reject", mount=tmp_path
    )

    assert status == 409
    assert payload["error"]["code"] == "already_decided"
    record = approvals.read("ship__r1", mount=tmp_path)
    assert record is not None and record["status"] == "approved"  # unchanged


def test_non_admin_decision_is_403_forbidden(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from offtake import rbac

    _record(tmp_path, requester="alice")
    _stub_run(monkeypatch)
    rbac.set_role("alice", "admin")  # keep an admin in the store …
    rbac.set_role("test", "developer")  # … so demoting the default one is legal

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )

    assert status == 403
    assert payload["error"]["code"] == "forbidden"
    record = approvals.read("ship__r1", mount=tmp_path)
    assert record is not None and record["status"] == "pending"  # unchanged


def test_self_approval_is_refused_and_record_stays_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, requester="test")  # the session subject requests it
    _stub_run(monkeypatch)

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )

    assert status == 403
    assert payload["error"]["code"] == "separation_of_duties"
    record = approvals.read("ship__r1", mount=tmp_path)
    assert record is not None and record["status"] == "pending"


def test_a_distinct_admin_approves_successfully(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from offtake import rbac

    _record(tmp_path, requester="alice")
    rbac.set_role("alice", "admin")
    _stub_run(monkeypatch)

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )

    assert status == 200
    assert payload["status"] == "approved"
    assert payload["approver"] == "test"
    assert payload["decided_at"] is not None


def test_scheduler_requested_apply_is_approvable_by_any_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, requester="scheduler")  # known non-user sentinel
    _stub_run(monkeypatch)

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )

    assert status == 200
    assert payload["status"] == "approved"


def test_reject_records_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, requester="alice")
    _stub_run(monkeypatch)

    status, payload = route_request(
        "POST",
        "/api/apply-requests/ship__r1/reject",
        body=b'{"reason": "needs review"}',
        mount=tmp_path,
    )

    assert status == 200
    assert payload["status"] == "rejected"
    assert payload["reason"] == "needs review"


def test_reject_with_a_non_string_reason_is_400(tmp_path: Path) -> None:
    _record(tmp_path, requester="alice")
    status, payload = route_request(
        "POST",
        "/api/apply-requests/ship__r1/reject",
        body=b'{"reason": 42}',
        mount=tmp_path,
    )
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"


# --- task 4.3: run_not_awaiting ---------------------------------------------


def test_approve_on_a_terminal_run_is_409_and_reject_closes_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, requester="alice")
    _stub_run(monkeypatch, state="failed")  # run died while the request pended

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )
    assert status == 409
    assert payload["error"]["code"] == "run_not_awaiting"
    record = approvals.read("ship__r1", mount=tmp_path)
    assert record is not None and record["status"] == "pending"  # stays pending until rejected

    status, payload = route_request(
        "POST",
        "/api/apply-requests/ship__r1/reject",
        body=b'{"reason": "run already finished"}',
        mount=tmp_path,
    )
    assert status == 200
    record = approvals.read("ship__r1", mount=tmp_path)
    assert record is not None and record["status"] == "rejected"  # closed


def test_decide_on_a_vanished_run_is_404(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, requester="alice")
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id, *a, **k: None)

    status, payload = route_request(
        "POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"
    record = approvals.read("ship__r1", mount=tmp_path)
    assert record is not None and record["status"] == "pending"


# --- task 4.4: audit events --------------------------------------------------


def test_approve_emits_one_audit_event_with_the_decision_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from offtake import audit

    _record(tmp_path, requester="alice")
    _stub_run(monkeypatch)

    route_request("POST", "/api/apply-requests/ship__r1/approve", mount=tmp_path)

    events, _ = audit.query(action="apply.approve")
    assert len(events) == 1
    event = events[0]
    assert event["actor"] == {"identity": "test", "type": "human"}
    assert event["target"] == "run:ship__r1"
    assert event["outcome"] == "success"
    assert event["detail"]["run_id"] == "ship__r1"
    assert event["detail"]["job"] == "ship"
    assert event["detail"]["decided_at"] is not None
    assert event["ts"]  # the event itself carries its timestamp


def test_reject_emits_one_audit_event_carrying_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from offtake import audit

    _record(tmp_path, requester="alice")
    _stub_run(monkeypatch)

    route_request(
        "POST",
        "/api/apply-requests/ship__r1/reject",
        body=b'{"reason": "hold"}',
        mount=tmp_path,
    )

    events, _ = audit.query(action="apply.reject")
    assert len(events) == 1
    event = events[0]
    assert event["actor"] == {"identity": "test", "type": "human"}
    assert event["detail"]["reason"] == "hold"
    assert event["detail"]["run_id"] == "ship__r1"

