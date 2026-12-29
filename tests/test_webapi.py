"""In-process tests for the control-plane API router (add-control-plane-ui, task 1.2).

No sockets: ``route_request`` is a pure function, so nothing binds a port.
"""

from pathlib import Path

import pytest

from offtake.webapi import PROJECT_DIR_ENV, default_jobs_file, route_request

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
