"""In-process tests for the control-plane API router (add-control-plane-ui, tasks 1.2, 2.2).

No sockets: ``route_request`` is a pure function, so nothing binds a port.
Airflow HTTP is mocked at ``urllib.request.urlopen``.
"""

import base64
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from offtake.webapi import (
    PROJECT_DIR_ENV,
    chip_for_state,
    default_jobs_file,
    route_request,
)

JOBS_YML = """\
version: 1
project: offtake_sample
jobs:
  - name: nightly
    schedule: "0 3 * * *"
    select: "tag:daily"
    target: dev
    freshness: true
    docs_refresh: true
  - name: on-demand
    target: dev
  - name: ship
    target: prod
    apply: true
"""


@pytest.fixture()
def jobs_file(tmp_path: Path) -> Path:
    path = tmp_path / "offtake.jobs.yml"
    path.write_text(JOBS_YML)
    return path


def get(path: str, jobs_file: Path | None = None) -> tuple[int, dict]:
    return route_request("GET", path, jobs_file=jobs_file)


# --- routing basics ---------------------------------------------------------


def test_health_ok():
    status, payload = route_request("GET", "/api/health")
    assert (status, payload) == (200, {"status": "ok"})


def test_jobs_lists_every_job_in_order(jobs_file: Path):
    status, payload = get("/api/jobs", jobs_file)
    assert status == 200
    assert [job["name"] for job in payload["jobs"]] == ["nightly", "on-demand", "ship"]


def test_query_string_is_stripped_before_routing(jobs_file: Path):
    status, _ = get("/api/jobs?job=nightly", jobs_file)
    assert status == 200


def test_unknown_path_is_404_json_envelope():
    status, payload = route_request("GET", "/api/nope")
    assert status == 404
    assert payload["error"]["code"] == "not_found"


@pytest.mark.parametrize("path", ["/api/health", "/api/jobs"])
def test_wrong_method_is_405_json_envelope(path: str):
    status, payload = route_request("POST", path)
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


# --- /api/jobs payload (design D3) ------------------------------------------


def test_job_payload_is_exactly_the_spec_fields(jobs_file: Path):
    _, payload = get("/api/jobs", jobs_file)
    assert payload["jobs"][0] == {
        "name": "nightly",
        "schedule": "0 3 * * *",
        "dbt_args": ["--select", "tag:daily", "--target", "dev"],
        "freshness": True,
        "docs_refresh": True,
        "apply": False,
        "environment": "Dev/CI",
    }


def test_manual_only_job_has_null_schedule(jobs_file: Path):
    _, payload = get("/api/jobs", jobs_file)
    on_demand = payload["jobs"][1]
    assert on_demand["name"] == "on-demand"
    assert on_demand["schedule"] is None
    assert on_demand["dbt_args"] == ["--target", "dev"]


def test_apply_job_reads_as_production_environment(jobs_file: Path):
    _, payload = get("/api/jobs", jobs_file)
    ship = payload["jobs"][2]
    assert ship["apply"] is True
    assert ship["environment"] == "Production"
    assert ship["dbt_args"] == ["--target", "prod"]


# --- job-spec failure paths (JSON envelope, never an exception) -------------


def test_missing_jobs_file_is_500_envelope(tmp_path: Path):
    status, payload = get("/api/jobs", tmp_path / "absent.yml")
    assert status == 500
    assert payload["error"]["code"] == "internal_error"
    assert "job spec unavailable" in payload["error"]["message"]


def test_unparsable_jobs_file_is_500_envelope(tmp_path: Path):
    path = tmp_path / "offtake.jobs.yml"
    path.write_text("- not\n- a mapping\n")
    status, payload = get("/api/jobs", path)
    assert status == 500
    assert payload["error"]["code"] == "internal_error"


def test_malformed_yaml_is_500_envelope(tmp_path: Path):
    path = tmp_path / "offtake.jobs.yml"
    path.write_text("jobs: [unclosed\n")
    status, payload = get("/api/jobs", path)
    assert status == 500
    assert payload["error"]["code"] == "internal_error"


def test_jobs_file_path_is_a_directory_is_500_envelope(tmp_path: Path):
    directory = tmp_path / "not-a-file"
    directory.mkdir()
    status, payload = get("/api/jobs", directory)
    assert status == 500
    assert payload["error"]["code"] == "internal_error"


# --- default jobs-file resolution (wires the ui-api service, task 1.3) ------


def test_default_jobs_file_follows_project_dir_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(PROJECT_DIR_ENV, str(tmp_path))
    assert default_jobs_file() == tmp_path / "offtake.jobs.yml"


def test_default_jobs_file_defaults_to_cwd(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(PROJECT_DIR_ENV, raising=False)
    assert default_jobs_file() == Path("offtake.jobs.yml")


# --- run history proxy (task 2.2, design D3/D5) -----------------------------


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


def _install_urlopen(monkeypatch, payload=None, error=None):
    """Record every Airflow API request; optionally raise on send."""
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        if error is not None:
            raise error
        return _FakeResponse(payload or {})

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


@pytest.fixture
def af_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AIRFLOW_BASE_URL", "http://af.example/airflow")
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_USER", "svc")
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_PASSWORD", "s3cret")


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


@pytest.mark.parametrize(
    ("state", "chip"),
    [("queued", "Queued"), ("running", "Running"), ("success", "Success"), ("failed", "Error")],
)
def test_chip_for_state_maps_all_four_states(state: str, chip: str):
    assert chip_for_state(state) == chip


def test_runs_list_url_auth_and_state_mapping(
    af_env, monkeypatch: pytest.MonkeyPatch, jobs_file: Path
):
    sent = _install_urlopen(monkeypatch, payload=DAG_RUNS)

    status, payload = route_request("GET", "/api/runs", jobs_file=jobs_file)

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


def test_run_detail_found_with_timings(af_env, monkeypatch: pytest.MonkeyPatch):
    sent = _install_urlopen(monkeypatch, payload=DAG_RUNS)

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
    _install_urlopen(monkeypatch, payload=DAG_RUNS)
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
    _install_urlopen(monkeypatch, payload=DAG_RUNS)
    _, payload = route_request("GET", "/api/runs/on-demand__running")
    assert payload["run"]["end_date"] is None
    assert payload["run"]["duration_seconds"] is None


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

    monkeypatch.setattr("offtake.webapi.AirflowAdapter", FakeAdapter)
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
