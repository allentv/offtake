"""Live step-log endpoint tests (add-run-log-pane tasks 2.1/2.2/2.3).

No sockets: Airflow HTTP is mocked at ``urllib.request.urlopen``, dispatched
per URL fragment (``logs/`` first — the log URL also contains
``taskInstances``/``dagRuns``). The wire body mirrors the payload recorded
against the reference stack (Airflow 2.10.5): ``{content, continuation_token}``
with ``content`` a Python repr of ``[(host, chunk)]`` — see
tests/test_airflow_logs.py for the recording. ``GET .../results`` stays
frozen under tests/test_webapi_runs.py.
"""

import base64
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from offtake import credentials, rbac
from offtake.webapi import route_request

RUN_ID = "nightly__20261229T030000000000"
LOG_URL = f"/api/runs/{RUN_ID}/logs/build"
LOG_TEXT = "line one\nline two\n"
TOKEN = "eyJlbmRfb2ZfbG9nIjp0cnVlLCJsb2dfcG9zIjo1MjQyfQ.MZ9vJVY2Y3QNyBSwLDOUF9NzYGg"


@pytest.fixture
def af_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AIRFLOW_BASE_URL", "http://af.example/airflow")
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_USER", "svc")
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_PASSWORD", "s3cret")


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


def _wire(text: str) -> dict:
    """The recorded Airflow 2.10.5 log body for readable text ``text``."""
    return {"content": str([("943f0c23c9c2", text)]), "continuation_token": TOKEN}


def _install_urlopen(monkeypatch, routes: dict, error: Exception | None = None):
    """Record every Airflow request; ``routes`` dispatches per URL fragment.

    A route value that is an Exception is raised (so only the log fetch can
    fail while run/steps resolution succeeds). ``error`` fails every call.
    """
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        if error is not None:
            raise error
        for fragment, response in routes.items():
            if fragment in request.full_url:
                if isinstance(response, Exception):
                    raise response
                return _FakeResponse(response)
        raise AssertionError(f"unexpected upstream URL: {request.full_url}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


DAG_RUNS = {
    "dag_runs": [
        {
            "dag_run_id": RUN_ID,
            "dag_id": "nightly",
            "state": "success",
            "run_type": "manual",
            "start_date": "2026-12-29T03:00:00+00:00",
            "end_date": "2026-12-29T03:05:00+00:00",
        }
    ]
}

TASK_INSTANCES = {
    "task_instances": [
        {"task_id": "build", "state": "success", "try_number": 1, "duration": 40.0,
         "start_date": "2026-12-29T03:00:00+00:00"},
        # Never-started step: the recorded try_number is 0 (see test docstring).
        {"task_id": "freshness", "state": None, "try_number": 0, "duration": None,
         "start_date": None},
    ]
}


def _routes(log_body=None) -> dict:
    routes = {"taskInstances": TASK_INSTANCES, "dagRuns": DAG_RUNS}
    if log_body is not None:
        routes = {"logs/": log_body, **routes}
    return routes


# --- 2.1: the tail window ----------------------------------------------------


def test_complete_log_within_cap(af_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))

    status, payload = route_request("GET", LOG_URL)

    assert status == 200
    assert set(payload) == {"run_id", "step", "content", "next_offset", "truncated"}
    assert payload["run_id"] == RUN_ID
    assert payload["step"] == "build"
    assert payload["content"] == LOG_TEXT
    assert payload["next_offset"] == len(LOG_TEXT.encode())
    assert payload["truncated"] is False
    # Upstream details: try_number 1, full content, server-side credentials.
    log_request = next(r for r in sent if "logs/" in r.full_url)
    assert log_request.full_url == (
        "http://af.example/airflow/api/v1/dags/nightly/dagRuns/"
        f"{RUN_ID}/taskInstances/build/logs/1?full_content=true"
    )
    expected = base64.b64encode(b"svc:s3cret").decode()
    assert log_request.get_header("Authorization") == f"Basic {expected}"
    assert log_request.get_header("Accept") == "application/json"


def test_offset_returns_only_appended_bytes(af_env, monkeypatch):
    routes = _routes(_wire(LOG_TEXT))
    _install_urlopen(monkeypatch, routes)

    _, first = route_request("GET", LOG_URL)
    appended = "line three (new)\n"
    routes["logs/"] = _wire(LOG_TEXT + appended)  # the log grew between polls

    status, second = route_request("GET", f"{LOG_URL}?offset={first['next_offset']}")

    assert status == 200
    assert second["content"] == appended
    assert second["truncated"] is False
    assert second["next_offset"] == len((LOG_TEXT + appended).encode())


def test_unchanged_log_yields_empty_content(af_env, monkeypatch):
    _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))

    _, first = route_request("GET", LOG_URL)
    status, second = route_request("GET", f"{LOG_URL}?offset={first['next_offset']}")

    assert status == 200
    assert second["content"] == ""
    assert second["next_offset"] == first["next_offset"]
    assert second["truncated"] is False


def test_oversized_log_serves_final_512_kib_with_marker(af_env, monkeypatch):
    big = "x" * (2 * 1024 * 1024)
    _install_urlopen(monkeypatch, _routes(_wire(big)))

    status, payload = route_request("GET", LOG_URL)

    assert status == 200
    assert len(payload["content"].encode()) == 512 * 1024
    assert payload["content"] == big[-(512 * 1024):]
    assert payload["truncated"] is True
    assert payload["next_offset"] == len(big)


def test_exactly_cap_serves_full_log_without_marker(af_env, monkeypatch):
    exact = "y" * (512 * 1024)  # boundary: window start is 0 → not truncated
    _install_urlopen(monkeypatch, _routes(_wire(exact)))

    status, payload = route_request("GET", LOG_URL)

    assert status == 200
    assert payload["content"] == exact
    assert payload["truncated"] is False
    assert payload["next_offset"] == 512 * 1024


def test_one_byte_over_cap_truncates_exactly_one_byte(af_env, monkeypatch):
    over = "z" * (512 * 1024 + 1)
    _install_urlopen(monkeypatch, _routes(_wire(over)))

    status, payload = route_request("GET", LOG_URL)

    assert status == 200
    assert payload["content"] == over[1:]
    assert payload["truncated"] is True
    assert payload["next_offset"] == len(over)


def test_offset_at_or_beyond_end_returns_empty(af_env, monkeypatch):
    _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))
    end = len(LOG_TEXT.encode())

    for offset in (end, end + 10):
        status, payload = route_request("GET", f"{LOG_URL}?offset={offset}")
        assert status == 200
        assert payload["content"] == ""
        assert payload["next_offset"] == end  # always the absolute end
        assert payload["truncated"] is False


# --- 2.1/2.2: request validation and error envelopes -------------------------


@pytest.mark.parametrize("bad", ["abc", "-1", "1.5", ""])
def test_bad_offset_is_400_invalid_offset(af_env, monkeypatch, bad: str):
    sent = _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))

    status, payload = route_request("GET", f"{LOG_URL}?offset={bad}")

    assert status == 400
    assert payload["error"]["code"] == "invalid_offset"
    assert sent == []  # validated before any upstream call


def test_post_is_405_method_not_allowed(af_env, monkeypatch):
    _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))

    status, payload = route_request("POST", LOG_URL)

    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


def test_unknown_run_is_404(af_env, monkeypatch):
    _install_urlopen(monkeypatch, {"dagRuns": {"dag_runs": []}})

    status, payload = route_request("GET", "/api/runs/ghost__1/logs/build")

    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_step_not_in_run_is_404_without_a_log_fetch(af_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))

    status, payload = route_request("GET", f"/api/runs/{RUN_ID}/logs/nope")

    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert not any("logs/" in request.full_url for request in sent)


def test_never_started_step_is_200_empty_without_a_log_fetch(af_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))

    status, payload = route_request("GET", f"/api/runs/{RUN_ID}/logs/freshness")

    assert status == 200
    assert payload["content"] == ""
    assert payload["next_offset"] == 0
    assert payload["truncated"] is False
    assert not any("logs/" in request.full_url for request in sent)


def test_missing_log_resource_is_200_empty(af_env, monkeypatch):
    missing = urllib.error.HTTPError("http://af.example", 404, "Not Found", Message(), None)
    _install_urlopen(monkeypatch, _routes(missing))

    status, payload = route_request("GET", LOG_URL)

    assert status == 200
    assert payload["content"] == ""
    assert payload["next_offset"] == 0
    assert payload["truncated"] is False


def test_unreachable_log_fetch_is_502(af_env, monkeypatch):
    down = urllib.error.URLError("connection refused")
    _install_urlopen(monkeypatch, _routes(down))

    status, payload = route_request("GET", LOG_URL)

    assert status == 502
    assert payload["error"]["code"] == "upstream_error"


def test_airflow_unreachable_at_run_lookup_is_502(af_env, monkeypatch):
    _install_urlopen(monkeypatch, {}, error=urllib.error.URLError("connection refused"))

    status, payload = route_request("GET", LOG_URL)

    assert status == 502
    assert payload["error"]["code"] == "upstream_error"


def test_upstream_5xx_is_502(af_env, monkeypatch):
    boom = urllib.error.HTTPError("http://af.example", 500, "boom", Message(), None)
    _install_urlopen(monkeypatch, _routes(boom))

    status, payload = route_request("GET", LOG_URL)

    assert status == 502
    assert payload["error"]["code"] == "upstream_error"


# --- 2.3: viewer gate (roles resolve fresh per request) ----------------------


def _as_viewer() -> None:
    rbac.set_role("alice", "admin")  # keep an admin in the store …
    rbac.set_role("test", "viewer")  # … so demoting the default one is legal


def test_viewer_role_reaches_the_200_path(af_env, monkeypatch):
    _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))
    _as_viewer()

    status, payload = route_request("GET", LOG_URL)

    assert status == 200
    assert payload["content"] == LOG_TEXT


def test_below_viewer_is_denied_with_no_log_content(af_env, monkeypatch):
    _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))
    _as_viewer()
    assert route_request("GET", LOG_URL)[0] == 200

    rbac.revoke_role("test")  # same session, fresh resolution: no role now

    status, payload = route_request("GET", LOG_URL)
    assert status == 403
    assert payload["error"]["code"] == "forbidden"
    assert "content" not in payload
    assert set(payload) == {"error"}


def test_machine_identity_with_read_scope_reaches_the_200_path(
    af_env, monkeypatch, tmp_path: Path
):
    _install_urlopen(monkeypatch, _routes(_wire(LOG_TEXT)))
    _as_viewer()
    rbac.set_role("bot", "viewer")
    store = credentials.CredentialStore(tmp_path / "credentials.json")
    _, token = store.issue("bot", ["artifacts:read"], subject="bot")

    status, payload = route_request(
        "GET", LOG_URL, store=store, headers={"Authorization": f"Bearer {token}"}
    )

    assert status == 200
    assert payload["content"] == LOG_TEXT
