"""``GET /api/audit`` and this change's emission call sites (add-audit-log tasks 3.x/4.x).

Covers the query route (filters, 400/405, empty trail, keyset pagination
stability), the admin-class permission wiring (401/403/200), trigger/rerun
emissions with the actor carried through, the audit-outage-doesn't-block
spec scenario, persistence of the add-rbac seam, and the catalog-driven
check that this change's own call sites emit only committed actions.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import jsonschema
import pytest

from offtake import audit, audit_store, auth, documents, rbac, webapi
from offtake.webapi import route_request


def _schema() -> dict[str, Any]:
    return json.loads(audit.SCHEMA_PATH.read_text(encoding="utf-8"))


def _seed(action: str, identity: str, target: str, detail: dict[str, Any] | None = None) -> str:
    audit.emit(
        identity=identity,
        actor_type="human",
        action=action,
        target=target,
        outcome="success",
        detail=detail if detail is not None else {"run_id": "r1"},
    )
    events, _ = audit.query(limit=1)
    return str(events[0]["id"])


def _backdate(seq: int, ts: str = "2020-01-01T00:00:00.000000Z") -> None:
    """Out-of-band timestamp pin (tests only) — for deterministic `since` bounds."""
    location = audit.store_location()
    for stored_seq, key in audit_store.list_events(location):
        if stored_seq == seq:
            document = documents.get(location, key)
            assert document is not None
            document["ts"] = ts
            documents.put(location, key, document)
            return
    raise AssertionError(f"no stored event with seq {seq}")


@pytest.fixture()
def no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the real guard without a session (add-login 401 path)."""
    monkeypatch.setattr(auth, "session_from_cookie", lambda cookie: None)


@pytest.fixture()
def triggered(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Airflow-less dispatch: record triggered job names, return a fixed run id."""
    names: list[str] = []

    def _trigger(self: object, name: str) -> str:
        names.append(name)
        return f"{name}__run1"

    monkeypatch.setattr(webapi.runs.AirflowAdapter, "trigger", _trigger)
    return names


# --- tasks 3.1/3.3: route and permission ---------------------------------------


def test_unauthenticated_request_is_401(no_session: None, jobs_file) -> None:
    status, payload = route_request("GET", "/api/audit", jobs_file=jobs_file)
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("role", ["viewer", "developer"])
def test_non_admin_roles_are_403(role: str, jobs_file) -> None:
    rbac.set_role("sam", role)
    status, payload = route_request(
        "GET", "/api/audit", jobs_file=jobs_file, identity=rbac.Identity("sam")
    )
    assert status == 403
    assert payload["error"]["code"] == "forbidden"


def test_admin_sees_an_empty_trail_as_200(jobs_file) -> None:
    # default session (conftest) subject "test" is the bootstrap admin
    status, payload = route_request("GET", "/api/audit", jobs_file=jobs_file)
    assert status == 200
    assert payload == {"events": [], "next_cursor": None}


def test_non_get_is_405_in_the_uniform_envelope(jobs_file) -> None:
    status, payload = route_request("POST", "/api/audit", jobs_file=jobs_file)
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


def test_filters_combine_with_and_and_unknown_params_are_ignored(jobs_file) -> None:
    _seed("apply.approve", "alice", "run:r1")
    _backdate(1)
    _seed("run.trigger", "alice", "job:nightly")
    _seed("run.trigger", "bob", "job:on-demand")

    def ids(query: str) -> list[str]:
        status, payload = route_request("GET", f"/api/audit?{query}", jobs_file=jobs_file)
        assert status == 200
        return [event["id"] for event in payload["events"]]

    newest_first = ids("")  # seq 3, 2, 1
    assert ids("actor=alice") == [newest_first[1], newest_first[2]]  # seq 2 then backdated seq 1
    assert ids("action=run.trigger") == [newest_first[0], newest_first[1]]
    assert ids("actor=alice&action=run.trigger") == [newest_first[1]]  # AND, not OR
    assert ids("since=2021-01-01T00:00:00Z") == [newest_first[0], newest_first[1]]  # excludes 2020
    assert ids("bogus=1&limit=3") == newest_first  # unknown params are no-ops


@pytest.mark.parametrize(
    "query",
    [
        "since=not-a-timestamp",
        "since=2026-01-01",  # RFC 3339 requires an offset
        "limit=0",
        "limit=501",
        "limit=abc",
        "cursor=not-a-seq",
    ],
)
def test_malformed_filter_cursor_or_limit_is_400(query: str, jobs_file) -> None:
    _seed("run.trigger", "alice", "job:nightly")
    status, payload = route_request("GET", f"/api/audit?{query}", jobs_file=jobs_file)
    assert status == 400
    assert payload["error"]["code"] == "invalid_query"


# --- task 3.2: keyset pagination ------------------------------------------------


def test_pages_are_newest_first_and_stable_across_appends(jobs_file) -> None:
    first = _seed("run.trigger", "alice", "job:a")
    second = _seed("run.trigger", "alice", "job:b")
    third = _seed("run.trigger", "alice", "job:c")

    status, page1 = route_request("GET", "/api/audit?limit=2", jobs_file=jobs_file)
    assert status == 200
    assert [event["id"] for event in page1["events"]] == [third, second]
    assert page1["next_cursor"] is not None

    _seed("run.trigger", "bob", "job:d")  # appended between the two requests

    status, page2 = route_request(
        "GET", f"/api/audit?limit=2&cursor={page1['next_cursor']}", jobs_file=jobs_file
    )
    assert status == 200
    assert [event["id"] for event in page2["events"]] == [first]  # no repeats, no gaps
    assert page2["next_cursor"] is None  # exhausted


def test_default_limit_is_50_with_an_exhaustion_cursor(jobs_file) -> None:
    for index in range(51):
        _seed("run.trigger", "alice", f"job:j{index}")

    status, page1 = route_request("GET", "/api/audit", jobs_file=jobs_file)
    assert status == 200
    assert len(page1["events"]) == 50
    assert page1["next_cursor"] is not None

    status, page2 = route_request(
        "GET", f"/api/audit?cursor={page1['next_cursor']}", jobs_file=jobs_file
    )
    assert status == 200
    assert len(page2["events"]) == 1
    assert page2["next_cursor"] is None
    ids = [event["id"] for event in page1["events"]] + [event["id"] for event in page2["events"]]
    assert len(set(ids)) == 51  # every event exactly once


# --- task 4.1: emission from the trigger/rerun routes ---------------------------


def test_trigger_emits_one_event_with_the_actor_and_unchanged_response(
    triggered: list[str], jobs_file
) -> None:
    status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file)
    assert status == 200
    assert payload == {"run_id": "nightly__run1"}  # response shape unchanged

    events, _ = audit.query(action="run.trigger")
    assert len(events) == 1
    event = events[0]
    jsonschema.validate(event, _schema())
    assert event["actor"] == {"identity": "test", "type": "human"}
    assert event["target"] == "job:nightly"
    assert event["outcome"] == "success"
    assert event["detail"] == {"run_id": "nightly__run1"}


def test_rerun_emits_with_the_actor_carried_through(
    monkeypatch: pytest.MonkeyPatch, triggered: list[str], jobs_file
) -> None:
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_id": "nightly"})
    status, payload = route_request("POST", "/api/runs/r1/rerun", jobs_file=jobs_file)
    assert status == 200
    assert payload == {"run_id": "nightly__run1"}

    events, _ = audit.query(action="run.rerun")
    assert len(events) == 1
    event = events[0]
    jsonschema.validate(event, _schema())
    assert event["actor"] == {"identity": "test", "type": "human"}
    assert event["target"] == "run:r1"
    assert event["detail"] == {"run_id": "nightly__run1"}


def test_rejected_trigger_and_rerun_still_emit_failure_events(
    monkeypatch: pytest.MonkeyPatch, triggered: list[str], jobs_file
) -> None:
    status, payload = route_request("POST", "/api/jobs/nope/run", jobs_file=jobs_file)
    assert (status, payload["error"]["code"]) == (404, "not_found")

    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: None)
    status, payload = route_request("POST", "/api/runs/ghost/rerun", jobs_file=jobs_file)
    assert (status, payload["error"]["code"]) == (404, "not_found")

    events, _ = audit.query(limit=10)
    assert len(events) == 2
    by_action = {event["action"]: event for event in events}
    assert set(by_action) == {"run.trigger", "run.rerun"}
    assert by_action["run.trigger"]["outcome"] == "failure"
    assert by_action["run.trigger"]["target"] == "job:nope"
    assert "unknown job" in by_action["run.trigger"]["detail"]["reason"]
    assert by_action["run.rerun"]["outcome"] == "failure"
    assert by_action["run.rerun"]["target"] == "run:ghost"
    for event in events:
        jsonschema.validate(event, _schema())


def test_audit_outage_never_blocks_a_trigger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    caplog: pytest.LogCaptureFixture,
    triggered: list[str],
    jobs_file,
) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv(audit.DB_ENV, str(blocker / "audit.db"))

    with caplog.at_level(logging.ERROR):
        status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file)
    assert status == 200
    assert payload == {"run_id": "nightly__run1"}
    assert "audit event write failed" in caplog.text


# --- task 4.2: catalog-driven seam check ---------------------------------------


def test_this_changes_call_sites_emit_only_committed_catalog_actions(
    monkeypatch: pytest.MonkeyPatch, triggered: list[str], jobs_file
) -> None:
    schema = _schema()
    route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file)  # run.trigger success
    route_request("POST", "/api/jobs/nope/run", jobs_file=jobs_file)  # run.trigger failure
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_id": "nightly"})
    route_request("POST", "/api/runs/r1/rerun", jobs_file=jobs_file)  # run.rerun success
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: None)
    route_request("POST", "/api/runs/ghost/rerun", jobs_file=jobs_file)  # run.rerun failure

    events, next_cursor = audit.query(limit=50)
    assert next_cursor is None
    assert {event["action"] for event in events} == {"run.trigger", "run.rerun"}
    assert {event["outcome"] for event in events} == {"success", "failure"}
    for event in events:
        jsonschema.validate(event, schema)  # every emitted event against the committed schema
