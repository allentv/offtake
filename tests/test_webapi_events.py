"""Route-level tests for the signed CI event ingress (add-ci-event-ingress).

Exercises the whole ordered pipeline (design D4) through the socket-free
``route_request`` seam: the rejection taxonomy, merged-close dispatch over a
stubbed subprocess, idempotent replay, the audit-sink hook, and the end-to-end
delivery documented for senders in docs/ci.md.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from offtake import artifacts, events
from offtake.webapi import route_request

SECRET = "test-events-secret"
PROJECT = "sample"
EVENTS_PATH = "/api/events"


def _envelope(
    event_id: str = "evt-1", event_type: str = "pr.opened", *, merged: bool | None = None, **overrides
) -> dict:
    payload: dict = {"pr": 42, "branch": "feat/x", "commit": "abc123", "project": PROJECT}
    if merged is not None:
        payload["merged"] = merged
    envelope = {
        "v": 1,
        "type": event_type,
        "id": event_id,
        "occurred_at": "2027-01-01T00:00:00Z",
        "payload": payload,
    }
    envelope.update(overrides)
    return envelope


def _signed(
    envelope: dict, *, secret: str | None = SECRET, timestamp: int | str | None = None
) -> tuple[bytes, dict]:
    """The documented signing recipe: HMAC-SHA256 over ``"<timestamp>.<body>"``."""
    body = json.dumps(envelope).encode("utf-8")
    ts = str(int(time.time()) if timestamp is None else timestamp)
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        mac = hmac.new(secret.encode("utf-8"), ts.encode("utf-8") + b"." + body, hashlib.sha256)
        headers["X-Offtake-Timestamp"] = ts
        headers["X-Offtake-Signature"] = "sha256=" + mac.hexdigest()
    return body, headers


def _post(body: bytes, headers: dict, store) -> tuple[int, dict]:
    return route_request("POST", EVENTS_PATH, body=body, headers=headers, mount=store)


def _assert_rejected(result: tuple[int, dict], status: int, code: str, store, event_id: str = "evt-1") -> None:
    got, payload = result
    assert (got, payload.get("error", {}).get("code")) == (status, code), payload
    assert set(payload) == {"error"}
    assert not artifacts.event_exists(store, PROJECT, event_id), "rejected delivery must leave no record"


class _CleanupStub:
    """Records every ``offtake ci cleanup`` invocation and returns its exit code."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.exit_code = 0

    def __call__(self, command, capture_output, check):
        self.calls.append(command)
        return subprocess.CompletedProcess(command, self.exit_code, b"", b"cleanup stderr")


@pytest.fixture
def store(tmp_path):
    return tmp_path


@pytest.fixture(autouse=True)
def _events_env(monkeypatch, store):
    monkeypatch.setenv(events.SECRET_ENV, SECRET)
    monkeypatch.setenv(events.PROJECT_DIR_ENV, str(store / "project"))
    events.set_audit_sink(None)
    yield
    events.set_audit_sink(None)


@pytest.fixture
def cleanup(monkeypatch):
    stub = _CleanupStub()
    monkeypatch.setattr(events, "subprocess", SimpleNamespace(run=stub))
    return stub


# --- 4.1/4.2: plumbing and the method gate ---------------------------------


def test_existing_routes_are_unaffected_by_the_body_and_header_seams(jobs_file) -> None:
    status, payload = route_request(
        "GET", "/api/jobs", jobs_file=jobs_file, body=b"", headers={"X-Test": "1"}
    )
    assert status == 200, payload
    assert "jobs" in payload


def test_get_on_events_is_method_not_allowed(store) -> None:
    status, payload = route_request("GET", EVENTS_PATH, mount=store)
    assert (status, payload["error"]["code"]) == (405, "method_not_allowed")


# --- 3.1: signature and timestamp ------------------------------------------


def test_valid_signature_is_accepted_with_the_success_body(store) -> None:
    body, headers = _signed(_envelope())
    status, payload = _post(body, headers, store)
    assert (status, payload) == (200, {"event_id": "evt-1", "duplicate": False})


def test_missing_content_type_is_rejected(store) -> None:
    body, headers = _signed(_envelope())
    del headers["Content-Type"]
    _assert_rejected(_post(body, headers, store), 415, "unsupported_media_type", store)


def test_wrong_secret_is_rejected(store) -> None:
    body, headers = _signed(_envelope(), secret="not-the-deployed-secret")
    _assert_rejected(_post(body, headers, store), 401, "invalid_signature", store)


def test_missing_signature_header_is_rejected(store) -> None:
    body, headers = _signed(_envelope())
    del headers["X-Offtake-Signature"]
    _assert_rejected(_post(body, headers, store), 401, "invalid_signature", store)


def test_missing_timestamp_header_is_rejected(store) -> None:
    body, headers = _signed(_envelope())
    del headers["X-Offtake-Timestamp"]
    _assert_rejected(_post(body, headers, store), 401, "invalid_signature", store)


def test_non_numeric_timestamp_header_is_rejected(store) -> None:
    body, headers = _signed(_envelope(), timestamp="not-a-time")
    _assert_rejected(_post(body, headers, store), 401, "invalid_signature", store)


def test_stale_timestamp_is_rejected(store) -> None:
    body, headers = _signed(_envelope(), timestamp=int(time.time()) - 1000)
    _assert_rejected(_post(body, headers, store), 401, "stale_timestamp", store)


def test_no_secret_configured_fails_closed(monkeypatch, store) -> None:
    monkeypatch.delenv(events.SECRET_ENV)
    body, headers = _signed(_envelope())
    _assert_rejected(_post(body, headers, store), 503, "events_disabled", store)


# --- 3.2: envelope, version, type ------------------------------------------


def test_invalid_envelope_is_rejected(store) -> None:
    envelope = _envelope()
    del envelope["payload"]["commit"]
    body, headers = _signed(envelope)
    _assert_rejected(_post(body, headers, store), 400, "invalid_envelope", store)


def test_unsupported_version_names_the_supported_one(store) -> None:
    body, headers = _signed(_envelope(v=2))
    status, payload = _post(body, headers, store)
    _assert_rejected((status, payload), 400, "unsupported_version", store)
    assert "1" in payload["error"]["message"], payload


def test_unknown_event_type_is_rejected(store) -> None:
    body, headers = _signed(_envelope(event_type="pr.reopened"))
    _assert_rejected(_post(body, headers, store), 400, "unknown_event_type", store)


def test_extra_fields_are_ignored_within_a_supported_version(store) -> None:
    envelope = _envelope()
    envelope["extra"] = "from a newer sender"
    envelope["payload"]["extra"] = "likewise"
    body, headers = _signed(envelope)
    status, payload = _post(body, headers, store)
    assert (status, payload) == (200, {"event_id": "evt-1", "duplicate": False})


def test_project_must_be_one_path_segment(store) -> None:
    envelope = _envelope()
    envelope["payload"]["project"] = "../../escape"
    body, headers = _signed(envelope)
    _assert_rejected(_post(body, headers, store), 400, "invalid_envelope", store)


# --- non-action events: recorded for attribution ---------------------------


def test_pushed_event_is_recorded_durably_without_dispatch(store, cleanup) -> None:
    envelope = _envelope(event_type="pr.pushed")
    body, headers = _signed(envelope)
    status, payload = _post(body, headers, store)
    assert status == 200, payload
    record = artifacts.read_event(store, PROJECT, "evt-1")
    assert record is not None
    assert record["envelope"]["payload"] == envelope["payload"]
    assert record["action"] is None
    assert record["recorded_at"]
    assert cleanup.calls == []


# --- 5.1/5.2: merged-close cleanup dispatch --------------------------------


def test_merged_close_dispatches_cleanup_and_reports_exit_zero(store, cleanup) -> None:
    body, headers = _signed(_envelope(event_type="pr.closed", merged=True))
    status, payload = _post(body, headers, store)
    assert status == 200, payload
    assert payload["event_id"] == "evt-1"
    assert payload["duplicate"] is False
    assert payload["action"] == {"kind": "schema_cleanup", "exit_code": 0}
    assert len(cleanup.calls) == 1
    assert cleanup.calls[0] == [
        sys.executable,
        "-m",
        "offtake.cli",
        "ci",
        "cleanup",
        "--project",
        str(store / "project"),
        "--pr",
        "42",
    ]
    assert artifacts.event_exists(store, PROJECT, "evt-1")


@pytest.mark.parametrize("exit_code", [1, 2])
def test_cleanup_failure_is_surfaced_and_keeps_the_id_retryable(store, cleanup, exit_code) -> None:
    cleanup.exit_code = exit_code
    body, headers = _signed(_envelope(event_type="pr.closed", merged=True))
    status, payload = _post(body, headers, store)
    _assert_rejected((status, payload), 500, "action_failed", store)
    message = payload["error"]["message"]
    assert "PR 42" in message, message
    assert f"exit code {exit_code}" in message, message
    assert len(cleanup.calls) == 1


def test_unmerged_close_records_without_dispatching(store, cleanup) -> None:
    body, headers = _signed(_envelope(event_type="pr.closed", merged=False))
    status, payload = _post(body, headers, store)
    assert status == 200, payload
    assert "action" not in payload
    assert cleanup.calls == []
    assert artifacts.event_exists(store, PROJECT, "evt-1")


# --- store failure ---------------------------------------------------------


def test_event_store_failure_fails_the_delivery(monkeypatch, fake_s3) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://bucket/root")
    fake_s3.exc = ConnectionError("store down")
    body, headers = _signed(_envelope(event_type="pr.pushed"))
    status, payload = route_request("POST", EVENTS_PATH, body=body, headers=headers)
    assert (status, payload["error"]["code"]) == (500, "event_store_unavailable"), payload


# --- 6.1: idempotent replay ------------------------------------------------


def test_repeat_delivery_replays_the_stored_outcome_without_redispatch(store, cleanup) -> None:
    body, headers = _signed(_envelope(event_type="pr.closed", merged=True))
    first = _post(body, headers, store)
    assert first[1]["duplicate"] is False
    replay = _post(body, headers, store)
    assert replay[0] == 200, replay
    assert replay[1] == {
        "event_id": "evt-1",
        "duplicate": True,
        "action": {"kind": "schema_cleanup", "exit_code": 0},
    }
    assert len(cleanup.calls) == 1, "replay must dispatch nothing"


# --- 6.2: audit-sink hook --------------------------------------------------


def test_sink_receives_the_recorded_event_exactly_once(store) -> None:
    received: list[dict] = []
    events.set_audit_sink(received.append)
    body, headers = _signed(_envelope())
    assert _post(body, headers, store)[0] == 200
    _post(body, headers, store)  # replay records nothing new
    assert len(received) == 1
    assert received[0]["envelope"]["id"] == "evt-1"


def test_raising_sink_never_fails_a_recorded_delivery(store) -> None:
    def boom(_record: dict) -> None:
        raise RuntimeError("sink unavailable")

    events.set_audit_sink(boom)
    body, headers = _signed(_envelope())
    status, payload = _post(body, headers, store)
    assert (status, payload) == (200, {"event_id": "evt-1", "duplicate": False})
    assert artifacts.event_exists(store, PROJECT, "evt-1")


def test_no_registered_sink_changes_nothing(store) -> None:
    body, headers = _signed(_envelope())
    status, payload = _post(body, headers, store)
    assert (status, payload) == (200, {"event_id": "evt-1", "duplicate": False})
    assert artifacts.event_exists(store, PROJECT, "evt-1")


# --- 7.1: the documented sender recipe -------------------------------------


def test_documented_signing_recipe_reproduces_a_passing_delivery(store, cleanup) -> None:
    """docs/ci.md's signing snippet, run verbatim against the seam."""
    envelope = _envelope("evt-docs", "pr.closed", merged=True)
    body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = "sha256=" + hmac.new(
        SECRET.encode("utf-8"), timestamp.encode("utf-8") + b"." + body, hashlib.sha256
    ).hexdigest()
    status, payload = route_request(
        "POST",
        EVENTS_PATH,
        body=body,
        headers={
            "Content-Type": "application/json",
            "X-Offtake-Timestamp": timestamp,
            "X-Offtake-Signature": signature,
        },
        mount=store,
    )
    assert status == 200, payload
    assert payload == {
        "event_id": "evt-docs",
        "duplicate": False,
        "action": {"kind": "schema_cleanup", "exit_code": 0},
    }


# --- 8.1: end-to-end path --------------------------------------------------


def test_end_to_end_merged_close_then_replay(store, cleanup) -> None:
    received: list[dict] = []
    events.set_audit_sink(received.append)
    envelope = _envelope("evt-e2e", "pr.closed", merged=True)
    body, headers = _signed(envelope)

    status, payload = _post(body, headers, store)
    assert status == 200, payload
    assert payload["action"]["exit_code"] == 0
    record = artifacts.read_event(store, PROJECT, "evt-e2e")
    assert record is not None
    assert record["envelope"] == envelope
    assert record["action"] == {"kind": "schema_cleanup", "exit_code": 0}
    assert len(received) == 1

    replay_status, replay = _post(body, headers, store)
    assert replay_status == 200, replay
    assert replay["duplicate"] is True
    assert replay["action"]["exit_code"] == 0
    assert len(cleanup.calls) == 1, "replay must not re-dispatch cleanup"
    assert len(received) == 1, "replay must not re-emit to the sink"
