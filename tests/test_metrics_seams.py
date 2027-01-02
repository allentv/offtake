"""Seam counter tests (add-control-plane-observability tasks 2.1-2.5).

Each test proves its counter bumps at the exact seam AND that the seam's
contract is unchanged: the 503 store envelope still fails closed, throttle
429s still answer `throttled`, a failing audit store still never blocks the
originating request, develop releases its slot on every path, and the HTTP
counters label by route template so run ids never leak into the exposition.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.error
from collections.abc import Iterator

import pytest
from botocore.exceptions import EndpointConnectionError
from starlette.testclient import TestClient
from test_develop_executor import _stub

from offtake import artifacts, audit, auth, credentials, develop, develop_lease, documents, metrics, webapi
from offtake.webapi import route_request
from offtake.webapi.app import create_app
from offtake.webapi.payloads import ApiError

CLIENT = "10.0.0.44"
PASSWORD = "correct-horse"


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch: pytest.MonkeyPatch, tmp_path, _hermetic_artifacts_root: None) -> Iterator[None]:
    metrics.reset()
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))  # fresh auth counters per test
    yield
    metrics.reset()


def _login_body(username: str = "dev", password: str = PASSWORD) -> bytes:
    return json.dumps({"username": username, "password": password}).encode()


def _verifier(username: str = "dev", iterations: int = 1000) -> str:
    """One ``OFFTAKE_AUTH_USERS`` line for a known password (fast PBKDF2)."""
    salt = b"offtake-login-test"
    digest = hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), salt, iterations)
    return f"{username}:pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


# --- 2.1: store_unavailable -------------------------------------------------


def test_store_outage_answer_is_503_and_bumps_the_counter(
    jobs_file, fake_s3, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(webapi.auth, "_credential_store_instance", None)  # rebuild from the env below
    monkeypatch.setenv(credentials.STORE_ENV, "s3://state/control-plane/credentials.json")
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://state")

    status, payload = route_request(
        "GET", "/api/jobs", jobs_file=jobs_file, headers={"Authorization": "Bearer otk_dead_beef"}
    )

    assert (status, payload["error"]["code"]) == (503, "store_unavailable")
    assert metrics.get("offtake_store_unavailable_total") == 1.0


# --- 2.2: login throttle ------------------------------------------------------


def test_throttled_login_bumps_the_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(auth.THROTTLE_LIMIT):
        auth.record_failure(CLIENT, "alice")

    status, payload = route_request("POST", "/api/auth/login", body=_login_body("alice"), client=CLIENT)

    assert (status, payload["error"]["code"]) == (429, "throttled")
    assert metrics.get("offtake_login_throttle_trips_total") == 1.0


def test_throttled_device_request_bumps_the_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(auth.THROTTLE_LIMIT):
        auth.record_failure(CLIENT, "device-request")

    status, payload = route_request("POST", "/api/auth/device-requests", body=b"{}", client=CLIENT)

    assert (status, payload["error"]["code"]) == (429, "throttled")
    assert metrics.get("offtake_login_throttle_trips_total") == 1.0


def test_successful_login_does_not_bump_the_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, _verifier())

    status, payload = route_request("POST", "/api/auth/login", body=_login_body(), client=CLIENT)

    assert status == 200, payload
    assert metrics.get("offtake_login_throttle_trips_total") is None


# --- 2.3: audit write failures -------------------------------------------------


def test_audit_outage_bumps_the_counter_and_still_completes_the_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path, caplog: pytest.LogCaptureFixture, jobs_file
) -> None:
    def _trigger(self: object, name: str) -> str:
        return f"{name}__run1"

    monkeypatch.setattr(webapi.runs.AirflowAdapter, "trigger", _trigger)
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv(audit.DB_ENV, str(blocker / "audit.db"))

    with caplog.at_level(logging.ERROR):
        status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file)

    assert status == 200, payload
    assert payload == {"run_id": "nightly__run1"}
    assert "audit event write failed" in caplog.text
    assert metrics.get("offtake_audit_write_failures_total") == 1.0


# --- 2.4: develop in-flight + timeouts -----------------------------------------


def test_inflight_is_one_during_execution_and_zero_after(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    develop.reset_bounds()
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    seen: dict[str, int] = {}

    def _fake_run(ctx: object) -> dict:
        seen["during"] = develop.inflight()
        return {"ok": True}

    monkeypatch.setattr(develop, "_run", _fake_run)
    status, payload = develop.handle("preview", b'{"select": "m1"}', "alice")

    assert status == 200, payload
    assert seen["during"] == 1
    assert develop.inflight() == 0
    assert metrics.get("offtake_develop_timeouts_total") is None


def test_lease_timeout_bumps_the_counter_and_holds_no_slot(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    develop.reset_bounds()
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.setitem(develop.TIMEOUTS, "preview", 0.3)
    documents.create_if_absent(  # an unexpired foreign lease holds dave's identity
        artifacts.artifacts_root(),
        f"{develop_lease.LEASE_DIR}/dave.json",
        {"owner": "foreign-holder", "expires_at": time.time() + develop_lease.LEASE_TTL},
    )
    with pytest.raises(ApiError) as excinfo:
        develop.handle("preview", b'{"select": "m1"}', "dave")

    assert (excinfo.value.status, excinfo.value.code) == (504, "execution_timeout")
    assert metrics.get("offtake_develop_timeouts_total") == 1.0
    assert develop.inflight() == 0


def test_expired_deadline_in_spawn_bumps_the_counter(tmp_path) -> None:
    develop.reset_bounds()
    with pytest.raises(ApiError) as excinfo:
        develop._spawn(
            ["/bin/true"], cwd=tmp_path, env=dict(os.environ), deadline=time.monotonic() - 1, action="preview"
        )

    assert (excinfo.value.status, excinfo.value.code) == (504, "execution_timeout")
    assert metrics.get("offtake_develop_timeouts_total") == 1.0


def test_child_timeout_bumps_the_counter_and_releases_the_slot(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    develop.reset_bounds()
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    body = """
if cmd == "parse":
    time.sleep(30)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, body))
    monkeypatch.setitem(develop.TIMEOUTS, "preview", 0.4)

    with pytest.raises(ApiError) as excinfo:
        develop.handle("preview", b'{"select": "m1"}', "alice")

    assert (excinfo.value.status, excinfo.value.code) == (504, "execution_timeout")
    assert metrics.get("offtake_develop_timeouts_total") == 1.0
    assert develop.inflight() == 0  # slot released despite the timeout path


# --- 2.5: HTTP request counts ---------------------------------------------------


def _airflow_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(webapi.runs, "find_run", _raise)


def test_two_run_ids_on_one_route_produce_one_bounded_label(monkeypatch: pytest.MonkeyPatch) -> None:
    _airflow_down(monkeypatch)
    client = TestClient(create_app())
    first = client.get("/api/runs/run-a")
    second = client.get("/api/runs/run-b")

    assert first.status_code == second.status_code == 502
    rendered = metrics.render()
    assert 'offtake_http_requests_total{method="GET",status="502",route="/api/runs/{run_id}"} 2' in rendered
    assert "run-a" not in rendered
    assert "run-b" not in rendered


def test_unmatched_raw_path_never_becomes_a_label_value() -> None:
    client = TestClient(create_app())
    response = client.get("/api/no-such-route/at/all")

    assert response.status_code == 404
    rendered = metrics.render()
    assert 'status="404",route="<unmatched>"' in rendered
    assert "/api/no-such-route" not in rendered
