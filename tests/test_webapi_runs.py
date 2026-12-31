"""Run-history proxy, trigger, and step-timeline tests (add-control-plane-ui).

Covers tasks 2.2–2.4 and the run-detail step timeline (spec: run-monitoring).
No sockets: Airflow HTTP is mocked at ``urllib.request.urlopen``; triggers
use a fake adapter.
"""

import base64
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from offtake.webapi import chip_for_state, route_request, step_status

# --- fixtures ---------------------------------------------------------------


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


def _install_urlopen(monkeypatch, payload=None, error=None, routes=None):
    """Record every Airflow API request; optionally raise on send.

    ``routes`` dispatches per URL fragment so the run-detail flow can answer
    the run scan and the taskInstances fetch differently.
    """
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        if error is not None:
            raise error
        if routes:
            for fragment, response in routes.items():
                if fragment in request.full_url:
                    return _FakeResponse(response)
        return _FakeResponse(payload or {})

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


DAG_RUNS = {
    "dag_runs": [
        {
            "dag_run_id": "nightly__20261229T030000000000",
            "dag_id": "nightly",
            "state": "success",
            "run_type": "manual",
            "start_date": "2026-12-29T03:00:00+00:00",
            "end_date": "2026-12-29T03:05:00+00:00",
        },
        {
            "dag_run_id": "scheduled__2026-12-29T03:00:00+00:00",
            "dag_id": "nightly",
            "state": "failed",
            "run_type": "scheduled",
            "start_date": "2026-12-29T03:00:00+00:00",
            "end_date": "2026-12-29T03:02:00+00:00",
        },
        {
            "dag_run_id": "on-demand__queued",
            "dag_id": "on-demand",
            "state": "queued",
            "run_type": "manual",
            "start_date": None,
            "end_date": None,
        },
        {
            "dag_run_id": "on-demand__running",
            "dag_id": "on-demand",
            "state": "running",
            "run_type": "manual",
            "start_date": "2026-12-29T04:00:00+00:00",
            "end_date": None,
        },
    ]
}

# Airflow taskInstances for nightly__… — deliberately out of start order,
# with never-started steps interleaved, to pin the timeline ordering.
TASK_INSTANCES = {
    "task_instances": [
        {"task_id": "docs_refresh", "state": None, "duration": None, "start_date": None},
        {"task_id": "snapshot_run", "state": "skipped", "duration": None, "start_date": None},
        {
            "task_id": "freshness",
            "state": "success",
            "duration": 2.5,
            "start_date": "2026-12-29T03:02:00+00:00",
        },
        {
            "task_id": "build",
            "state": "failed",
            "duration": 40.0,
            "start_date": "2026-12-29T03:00:00+00:00",
        },
    ]
}


# --- run history proxy (task 2.2, design D3/D5) -----------------------------


@pytest.mark.parametrize(
    ("state", "chip"),
    [("queued", "Queued"), ("running", "Running"), ("success", "Success"), ("failed", "Error")],
)
def test_chip_for_state_maps_all_four_states(state: str, chip: str):
    assert chip_for_state(state) == chip


def test_runs_list_url_auth_and_state_mapping(
    af_env, monkeypatch: pytest.MonkeyPatch
):
    sent = _install_urlopen(monkeypatch, payload=DAG_RUNS)

    status, payload = route_request("GET", "/api/runs")

    assert status == 200
    request = sent[0]
    assert (
        request.full_url
        == "http://af.example/airflow/api/v1/dags/~/dagRuns?limit=100&order_by=-id"
    )
    expected = base64.b64encode(b"svc:s3cret").decode()
    assert request.get_header("Authorization") == f"Basic {expected}"
    assert [run["status"] for run in payload["runs"]] == [
        "Success",
        "Error",
        "Queued",
        "Running",
    ]
    assert [run["state"] for run in payload["runs"]] == [
        "success",
        "failed",
        "queued",
        "running",
    ]


def test_runs_job_filter_scopes_the_url(
    af_env, monkeypatch: pytest.MonkeyPatch, jobs_file: Path
):
    sent = _install_urlopen(monkeypatch, payload={"dag_runs": []})
    status, payload = route_request("GET", "/api/runs?job=nightly", jobs_file=jobs_file)
    assert status == 200
    assert payload["runs"] == []
    assert (
        sent[0].full_url
        == "http://af.example/airflow/api/v1/dags/nightly/dagRuns?limit=100&order_by=-id"
    )


def test_runs_unknown_job_filter_is_404_without_calling_airflow(
    af_env, monkeypatch: pytest.MonkeyPatch, jobs_file: Path
):
    sent = _install_urlopen(monkeypatch, payload=DAG_RUNS)
    status, payload = route_request("GET", "/api/runs?job=nope", jobs_file=jobs_file)
    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert "nope" in payload["error"]["message"]
    assert sent == []


# --- run detail (tasks 2.2, 2.4, step timeline) -----------------------------


def test_run_detail_found_with_timings(af_env, monkeypatch: pytest.MonkeyPatch):
    sent = _install_urlopen(
        monkeypatch, payload=DAG_RUNS, routes={"taskInstances": TASK_INSTANCES}
    )

    status, payload = route_request("GET", "/api/runs/nightly__20261229T030000000000")

    assert status == 200
    assert sent[0].full_url.endswith("/dags/~/dagRuns?limit=500&order_by=-id")
    run = payload["run"]
    assert run["run_id"] == "nightly__20261229T030000000000"
    assert run["job"] == "nightly"
    assert run["status"] == "Success"
    assert run["trigger"] == "manual"
    assert run["duration_seconds"] == 300.0


def test_run_detail_handles_scheduled_run_ids(af_env, monkeypatch: pytest.MonkeyPatch):
    _install_urlopen(
        monkeypatch, payload=DAG_RUNS, routes={"taskInstances": TASK_INSTANCES}
    )
    status, payload = route_request(
        "GET", "/api/runs/scheduled__2026-12-29T03:00:00+00:00"
    )
    assert status == 200
    assert payload["run"]["trigger"] == "scheduled"
    assert payload["run"]["status"] == "Error"
    assert payload["run"]["duration_seconds"] == 120.0


def test_run_detail_unknown_run_is_404(af_env, monkeypatch: pytest.MonkeyPatch):
    _install_urlopen(monkeypatch, payload=DAG_RUNS)
    status, payload = route_request("GET", "/api/runs/ghost__1")
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_running_run_has_null_end_and_duration(
    af_env, monkeypatch: pytest.MonkeyPatch
):
    _install_urlopen(
        monkeypatch, payload=DAG_RUNS, routes={"taskInstances": TASK_INSTANCES}
    )
    _, payload = route_request("GET", "/api/runs/on-demand__running")
    assert payload["run"]["end_date"] is None
    assert payload["run"]["duration_seconds"] is None


def test_run_detail_includes_ordered_step_timeline(
    af_env, monkeypatch: pytest.MonkeyPatch
):
    _install_urlopen(
        monkeypatch, payload=DAG_RUNS, routes={"taskInstances": TASK_INSTANCES}
    )

    status, payload = route_request("GET", "/api/runs/nightly__20261229T030000000000")

    assert status == 200
    steps = payload["steps"]
    # Earliest start first; never-started steps keep their order at the end.
    assert [step["task"] for step in steps] == [
        "build",
        "freshness",
        "docs_refresh",
        "snapshot_run",
    ]
    assert [step["status"] for step in steps] == ["Error", "Success", "Queued", "Cancelled"]
    assert [step["duration_seconds"] for step in steps] == [40.0, 2.5, None, None]


@pytest.mark.parametrize(
    ("state", "status"),
    [
        (None, "Queued"),
        ("queued", "Queued"),
        ("running", "Running"),
        ("up_for_retry", "Running"),
        ("success", "Success"),
        ("failed", "Error"),
        ("upstream_failed", "Error"),
        ("skipped", "Cancelled"),
        ("removed", "Cancelled"),
        ("never-heard-of-it", "Error"),
    ],
)
def test_step_status_maps_airflow_states(state, status):
    assert step_status(state) == status


# --- upstream failure envelopes ---------------------------------------------


def test_airflow_unreachable_is_502_envelope(
    af_env, monkeypatch: pytest.MonkeyPatch
):
    _install_urlopen(monkeypatch, error=urllib.error.URLError("connection refused"))
    status, payload = route_request("GET", "/api/runs")
    assert status == 502
    assert payload["error"]["code"] == "upstream_error"


def test_airflow_http_error_is_502_envelope(af_env, monkeypatch: pytest.MonkeyPatch):
    error = urllib.error.HTTPError("http://af.example", 500, "boom", Message(), None)
    _install_urlopen(monkeypatch, error=error)
    status, payload = route_request("GET", "/api/runs")
    assert status == 502
    assert payload["error"]["code"] == "upstream_error"
    assert "HTTP 500" in payload["error"]["message"]


# --- run-now / rerun triggers (task 2.3, design D3) -------------------------


def _install_adapter(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the adapter; returns the list of triggered job names."""
    triggered: list[str] = []

    class FakeAdapter:
        def trigger(self, job_name, overrides=None):
            triggered.append(job_name)
            return f"{job_name}__20261229T120000000000"

    monkeypatch.setattr("offtake.webapi.runs.AirflowAdapter", FakeAdapter)
    return triggered


def test_run_now_triggers_the_job_and_returns_run_id(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path
):
    triggered = _install_adapter(monkeypatch)

    status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file)

    assert status == 200
    assert payload["run_id"] == "nightly__20261229T120000000000"
    assert triggered == ["nightly"]


def test_run_now_unknown_job_is_404_without_triggering(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path
):
    triggered = _install_adapter(monkeypatch)

    status, payload = route_request("POST", "/api/jobs/nope/run", jobs_file=jobs_file)

    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert "nope" in payload["error"]["message"]
    assert triggered == []


def test_run_now_wrong_method_is_405(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path
):
    _install_adapter(monkeypatch)
    status, payload = route_request("GET", "/api/jobs/nightly/run", jobs_file=jobs_file)
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


def test_rerun_triggers_the_runs_own_job(af_env, monkeypatch: pytest.MonkeyPatch):
    _install_urlopen(monkeypatch, payload=DAG_RUNS)
    triggered = _install_adapter(monkeypatch)

    status, payload = route_request(
        "POST", "/api/runs/nightly__20261229T030000000000/rerun"
    )

    assert status == 200
    assert payload["run_id"] == "nightly__20261229T120000000000"
    assert triggered == ["nightly"]


def test_rerun_unknown_run_is_404_without_triggering(
    af_env, monkeypatch: pytest.MonkeyPatch
):
    _install_urlopen(monkeypatch, payload=DAG_RUNS)
    triggered = _install_adapter(monkeypatch)

    status, payload = route_request("POST", "/api/runs/ghost__1/rerun")

    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert triggered == []


def test_rerun_wrong_method_is_405(monkeypatch: pytest.MonkeyPatch):
    _install_adapter(monkeypatch)
    status, payload = route_request("GET", "/api/runs/x/rerun")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"
