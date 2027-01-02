"""Unit tests for the six doctor checks (add-dev-proxy task 7.2).

Every check's pass and fail path, with named failing output, driving the
mandated exit codes: dbt missing → 2, version mismatch → 2, endpoint 500 → 1.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from offtake import doctor

JOBS_YML = """\
version: 1
project: doctor_test
jobs:
  - name: nightly
    schedule: "0 3 * * *"
  - name: on-demand
"""

VERSION_JSON = '[{"name": "dbt-oss", "version": "2.0.15"}]'
ENDPOINT = "http://stack:8080"


def _http_ok(method: str, url: str, payload=None):
    if url.endswith("/api/version"):
        return 200, {"dbt_version": "2.0.15"}
    if url.endswith("/api/jobs"):
        return 200, []
    return 404, None


def _run_ok(argv: list[str], timeout: float):
    return SimpleNamespace(returncode=0, stdout=VERSION_JSON)


def _env(monkeypatch: pytest.MonkeyPatch, project: Path, *, with_jobs: bool = True) -> dict:
    """Stubs for every external dependency, so the six checks all pass."""
    if with_jobs:
        (project / "offtake.jobs.yml").write_text(JOBS_YML)
    monkeypatch.setattr(doctor, "which", lambda _name: "/usr/local/bin/dbt")
    monkeypatch.setattr(
        doctor.devstate,
        "load_identity",
        lambda: {"subject": "allen@test", "device_id": "dev-1"},
    )
    monkeypatch.setenv(doctor.artifacts.ARTIFACTS_ROOT_ENV, str(project / "artifacts"))
    monkeypatch.delenv(doctor.CI_SCHEMA_ENV, raising=False)
    monkeypatch.delenv(doctor.profiles.DEV_USER_ENV, raising=False)
    return {"project": project, "http": _http_ok, "run_cmd": _run_ok}


def _by_name(checks: list[doctor.Check], name: str) -> doctor.Check:
    return next(c for c in checks if c.name == name)


def _line_named(output: str, name: str) -> str:
    return next(line for line in output.splitlines() if name in line)


def _run_cmd_returning(stdout: str, returncode: int = 0):
    def run(argv: list[str], timeout: float):
        return SimpleNamespace(returncode=returncode, stdout=stdout)

    return run


# --- 1. dbt present --------------------------------------------------------


def test_dbt_missing_is_config_fail_and_exits_2(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setattr(doctor, "which", lambda _name: None)
    out = io.StringIO()
    code = doctor.run_doctor(ENDPOINT, out=out, **kw)
    assert code == 2
    line = _line_named(out.getvalue(), "dbt present")
    assert line.startswith("FAIL")
    assert "PATH" in line
    assert line.endswith("(config)")


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ('[{"name": "dbt-core", "version": "1.9.2"}, {"name": "dbt-duckdb", "version": "1.6.0"}]', "1.9.2"),
        ('{"version": "1.9.2"}', "1.9.2"),
        ("Core:\n  - installed: 1.9.2\n  - latest: 1.9.2\n\nPlugins:\n  - dbt-duckdb: not installed", "1.9.2"),
    ],
    ids=["json-list", "json-dict", "regex"],
)
def test_dbt_version_output_forms_pass(monkeypatch, tmp_path, stdout, expected):
    kw = _env(monkeypatch, tmp_path)
    kw["run_cmd"] = _run_cmd_returning(stdout)
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt present")
    assert check.ok
    assert expected in check.detail
    assert "dbt" in check.detail  # component named


def test_dbt_version_run_failure_is_config(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["run_cmd"] = _run_cmd_returning("boom on stderr", returncode=2)
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt present")
    assert not check.ok
    assert check.category == "config"
    assert "exited 2" in check.detail

    def exploding_run(argv: list[str], timeout: float):
        raise RuntimeError("dbt crashed")

    kw["run_cmd"] = exploding_run
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt present")
    assert not check.ok
    assert check.category == "config"
    assert "dbt crashed" in check.detail


def test_dbt_version_unparsable_is_config(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["run_cmd"] = _run_cmd_returning("dbt does not understand --output")
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt present")
    assert not check.ok
    assert check.category == "config"
    assert "version" in check.detail


# --- 2. dbt version matches the stack pin ----------------------------------


def test_version_mismatch_exits_2(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = lambda m, u, p=None: (
        (200, {"dbt_version": "1.9.2"}) if u.endswith("/api/version") else _http_ok(m, u, p)
    )
    out = io.StringIO()
    code = doctor.run_doctor(ENDPOINT, out=out, **kw)
    assert code == 2
    line = _line_named(out.getvalue(), "dbt version matches the stack pin")
    assert "local 2.0.15 != stack pin 1.9.2" in line
    assert line.endswith("(config)")


def test_stack_pin_null_is_config_fail(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = lambda m, u, p=None: (
        (200, {"dbt_version": None}) if u.endswith("/api/version") else _http_ok(m, u, p)
    )
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt version matches the stack pin")
    assert not check.ok
    assert check.category == "config"
    assert "no dbt version pin" in check.detail
    assert doctor.exit_code(doctor.run_checks(ENDPOINT, **kw)) == 2


def test_version_endpoint_http_500_exits_1(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = lambda m, u, p=None: (
        (500, {"error": "boom"}) if u.endswith("/api/version") else _http_ok(m, u, p)
    )
    out = io.StringIO()
    code = doctor.run_doctor(ENDPOINT, out=out, **kw)  # everything else healthy
    assert code == 1
    line = _line_named(out.getvalue(), "dbt version matches the stack pin")
    assert "HTTP 500" in line
    assert line.endswith("(runtime)")


def test_version_endpoint_transport_error_is_runtime(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)

    def http(method: str, url: str, payload=None):
        if url.endswith("/api/version"):
            raise RuntimeError("connection refused")
        return _http_ok(method, url, payload)

    kw["http"] = http
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt version matches the stack pin")
    assert not check.ok
    assert check.category == "runtime"
    assert "connection refused" in check.detail
    assert doctor.exit_code(doctor.run_checks(ENDPOINT, **kw)) == 1


def test_version_endpoint_non_json_body_is_runtime(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = lambda m, u, p=None: (
        (200, "not an object") if u.endswith("/api/version") else _http_ok(m, u, p)
    )
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "dbt version matches the stack pin")
    assert not check.ok
    assert check.category == "runtime"


# --- 3. profiles render ----------------------------------------------------


def test_profiles_render_failure_is_config(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setenv(doctor.profiles.DEV_USER_ENV, "***")  # unusable identity
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "profiles render")
    assert not check.ok
    assert check.category == "config"
    assert "unusable developer identity" in check.detail


def test_profiles_render_passes_and_restores_ci_schema_env(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setenv(doctor.CI_SCHEMA_ENV, "offtake_ci_7")
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "profiles render")
    assert check.ok
    assert doctor.CI_SCHEMA_ENV in check.detail
    assert os.environ[doctor.CI_SCHEMA_ENV] == "offtake_ci_7"  # restored, not leaked

    monkeypatch.delenv(doctor.CI_SCHEMA_ENV, raising=False)
    doctor.run_checks(ENDPOINT, **kw)
    assert doctor.CI_SCHEMA_ENV not in os.environ  # absent means absent afterwards


# --- 4. job spec parses ----------------------------------------------------


def test_job_spec_missing_names_the_file(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path, with_jobs=False)
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "job spec parses")
    assert not check.ok
    assert check.category == "config"
    assert "offtake.jobs.yml" in check.detail


def test_job_spec_invalid_names_the_file_and_reason(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path, with_jobs=False)
    (tmp_path / "offtake.jobs.yml").write_text("version: 99\nproject: x\njobs: []\n")
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "job spec parses")
    assert not check.ok
    assert check.category == "config"
    assert "offtake.jobs.yml" in check.detail
    assert "unsupported job spec version" in check.detail


def test_job_spec_valid_counts_jobs(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "job spec parses")
    assert check.ok
    assert "2 job(s)" in check.detail


def test_job_spec_violations_all_reported_in_order_and_exit_2(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path, with_jobs=False)
    (tmp_path / "offtake.jobs.yml").write_text(
        "version: 1\n"
        "project: p\n"
        "jobs:\n"
        "  - name: nightly\n"
        "    target: prod\n"
        "    bogus: 1\n"
        "  - target: dev\n"
    )

    out = io.StringIO()
    code = doctor.run_doctor(ENDPOINT, out=out, **kw)

    assert code == doctor.EXIT_CONFIG == 2
    printed = out.getvalue()
    assert "(config)" in printed
    expected = [
        "jobs[0]: unknown key(s): bogus",
        "job 'nightly': target 'prod' requires 'apply: true' — only apply jobs may write prod",
        "jobs[1]: 'name' is required and must be a non-empty string",
    ]
    positions = [printed.index(message) for message in expected]
    assert positions == sorted(positions)  # every problem, in document order


# --- 5. device grant -------------------------------------------------------


def _grant_http(status: int, body):
    def http(method: str, url: str, payload=None):
        if url.endswith("/api/version"):
            return 200, {"dbt_version": "2.0.15"}
        if url.endswith("/api/jobs"):
            return status, body
        return 404, None

    return http


def test_grant_no_identity_is_config(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setattr(doctor.devstate, "load_identity", lambda: None)
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "device grant")
    assert not check.ok
    assert check.category == "config"
    assert "run offtake dev login" in check.detail


def test_grant_no_endpoint_is_config(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    check = _by_name(doctor.run_checks(None, **kw), "device grant")
    assert not check.ok
    assert check.category == "config"
    assert "no stack endpoint could be resolved" in check.detail


def test_grant_401_is_config_mentioning_relogin(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = _grant_http(401, {"error": "unauthorized"})
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "device grant")
    assert not check.ok
    assert check.category == "config"
    assert "run offtake dev login again" in check.detail


def test_grant_200_is_ok_with_subject(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = _grant_http(200, [])
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "device grant")
    assert check.ok
    assert "subject 'allen@test'" in check.detail


def test_grant_403_is_ok_noting_missing_permission(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = _grant_http(403, {"error": "forbidden"})
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "device grant")
    assert check.ok
    assert "permission" in check.detail


def test_grant_500_is_runtime(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)
    kw["http"] = _grant_http(500, {"error": "boom"})
    checks = doctor.run_checks(ENDPOINT, **kw)
    check = _by_name(checks, "device grant")
    assert not check.ok
    assert check.category == "runtime"
    assert "HTTP 500" in check.detail
    assert doctor.exit_code(checks) == 1  # config-free run: runtime maps to 1


def test_grant_transport_error_is_runtime(monkeypatch, tmp_path):
    kw = _env(monkeypatch, tmp_path)

    def http(method: str, url: str, payload=None):
        if url.endswith("/api/jobs"):
            raise RuntimeError("stack down")
        return _http_ok(method, url, payload)

    kw["http"] = http
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "device grant")
    assert not check.ok
    assert check.category == "runtime"
    assert "stack down" in check.detail


# --- 6. artifact store reachable -------------------------------------------


def test_artifact_store_local_writable_is_ok(monkeypatch, tmp_path):
    root = tmp_path / "store"
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setenv(doctor.artifacts.ARTIFACTS_ROOT_ENV, str(root))
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "artifact store reachable")
    assert check.ok
    assert str(root) in check.detail
    assert root.is_dir()
    assert not list(root.iterdir())  # probe cleaned up after itself


def test_artifact_store_local_unwritable_is_config(monkeypatch, tmp_path):
    root = tmp_path / "readonly"
    root.mkdir()
    root.chmod(0o555)
    if os.access(root, os.W_OK):
        pytest.skip("running as root: chmod does not remove write access")
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setenv(doctor.artifacts.ARTIFACTS_ROOT_ENV, str(root))
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "artifact store reachable")
    assert not check.ok
    assert check.category == "config"
    assert str(root) in check.detail


def test_artifact_store_s3_client_failure_is_config(monkeypatch, tmp_path):
    def failing_client():
        raise RuntimeError("endpoint down")

    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setattr(doctor.artifacts, "_s3_client", failing_client)
    monkeypatch.setenv(doctor.artifacts.ARTIFACTS_ROOT_ENV, "s3://doctor-bucket/prefix")
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "artifact store reachable")
    assert not check.ok
    assert check.category == "config"
    assert "artifact store unreachable" in check.detail
    assert "endpoint down" in check.detail


def test_artifact_store_s3_head_bucket_is_ok(monkeypatch, tmp_path):
    class Client:
        def __init__(self):
            self.calls = []

        def head_bucket(self, **kwargs):
            self.calls.append(kwargs)

    client = Client()
    kw = _env(monkeypatch, tmp_path)
    monkeypatch.setattr(doctor.artifacts, "_s3_client", lambda: client)
    monkeypatch.setenv(doctor.artifacts.ARTIFACTS_ROOT_ENV, "s3://doctor-bucket/prefix")
    check = _by_name(doctor.run_checks(ENDPOINT, **kw), "artifact store reachable")
    assert check.ok
    assert "s3://doctor-bucket" in check.detail
    assert client.calls == [{"Bucket": "doctor-bucket"}]
