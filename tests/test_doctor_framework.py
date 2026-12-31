"""Unit tests for the doctor check framework (add-dev-proxy task 7.1).

Synthetic checks drive the exit-code precedence and reporting contract;
stubs drive ``run_doctor`` end-to-end without a stack or a dbt binary.
"""

from __future__ import annotations

import io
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

SIX_NAMES = [
    "dbt present",
    "dbt version matches the stack pin",
    "profiles render",
    "job spec parses",
    "device grant",
    "artifact store reachable",
]

VERSION_JSON = '[{"name": "dbt-oss", "version": "2.0.15"}]'


def _http_ok(method: str, url: str, payload=None):
    if url.endswith("/api/version"):
        return 200, {"dbt_version": "2.0.15"}
    if url.endswith("/api/jobs"):
        return 200, []
    return 404, None


def _run_ok(argv: list[str], timeout: float):
    return SimpleNamespace(returncode=0, stdout=VERSION_JSON)


def _healthy_env(monkeypatch: pytest.MonkeyPatch, project: Path, with_jobs: bool = True) -> dict:
    """Stubs for every external dependency, so the six checks all pass."""
    if with_jobs:
        (project / "offtake.jobs.yml").write_text(JOBS_YML)
    monkeypatch.setattr(doctor, "which", lambda _name: "/usr/local/bin/dbt")
    monkeypatch.setattr(
        doctor.devstate,
        "load_identity",
        lambda: {"subject": "allen", "device_id": "dev-1"},
    )
    monkeypatch.setenv(doctor.artifacts.ARTIFACTS_ROOT_ENV, str(project / "artifacts"))
    monkeypatch.delenv(doctor.CI_SCHEMA_ENV, raising=False)
    monkeypatch.delenv(doctor.profiles.DEV_USER_ENV, raising=False)
    return {"project": project, "http": _http_ok, "run_cmd": _run_ok}


def _line_named(output: str, name: str) -> str:
    return next(line for line in output.splitlines() if name in line)


# --- exit mapping (pure checks) --------------------------------------------


def test_all_pass_exits_0():
    checks = [
        doctor.Check("a", True, "fine", "config"),
        doctor.Check("b", True, "fine", "runtime"),
    ]
    assert doctor.exit_code(checks) == doctor.EXIT_OK == 0


def test_single_config_failure_exits_2():
    assert doctor.exit_code([doctor.Check("a", False, "broken", "config")]) == 2


def test_single_runtime_failure_exits_1():
    assert doctor.exit_code([doctor.Check("a", False, "exploded", "runtime")]) == 1


@pytest.mark.parametrize(
    "order",
    [("config", "runtime"), ("runtime", "config")],
    ids=["config-first", "runtime-first"],
)
def test_config_beats_runtime_regardless_of_order(order):
    checks = [
        doctor.Check("one", False, "broken", order[0]),
        doctor.Check("two", False, "exploded", order[1]),
    ]
    assert doctor.exit_code(checks) == 2


def test_no_checks_exits_0():
    assert doctor.exit_code([]) == 0


# --- reporting (run_doctor) ------------------------------------------------


def test_run_doctor_reports_every_check_without_fail_fast(monkeypatch):
    synthetic = [
        doctor.Check("alpha", False, "alpha is broken", "config"),
        doctor.Check("beta", True, "beta is fine", "runtime"),
        doctor.Check("gamma", False, "gamma exploded", "runtime"),
    ]
    monkeypatch.setattr(doctor, "run_checks", lambda *a, **kw: synthetic)
    out = io.StringIO()
    code = doctor.run_doctor(None, project=Path("."), http=_http_ok, out=out)
    text = out.getvalue()
    assert code == 2  # config failure dominates the runtime one
    assert "FAIL  alpha — alpha is broken (config)" in text
    assert "ok    beta — beta is fine" in text  # printed despite the FAIL before it
    assert "FAIL  gamma — gamma exploded (runtime)" in text


def test_run_doctor_handles_empty_detail(monkeypatch):
    monkeypatch.setattr(
        doctor,
        "run_checks",
        lambda *a, **kw: [doctor.Check("delta", False, "", "config")],
    )
    out = io.StringIO()
    code = doctor.run_doctor(None, project=Path("."), http=_http_ok, out=out)
    assert code == 2
    assert "FAIL  delta —  (config)" in out.getvalue()


def test_run_doctor_prints_all_six_checks_in_order(monkeypatch, tmp_path):
    kw = _healthy_env(monkeypatch, tmp_path)
    out = io.StringIO()
    code = doctor.run_doctor("http://stack:8080", out=out, **kw)
    assert code == 0
    lines = out.getvalue().splitlines()
    assert len(lines) == len(SIX_NAMES)
    for line, name in zip(lines, SIX_NAMES, strict=True):
        assert line.startswith("ok")
        assert line[6:].startswith(name)


def test_no_endpoint_fails_checks_two_and_five_as_config(monkeypatch, tmp_path):
    kw = _healthy_env(monkeypatch, tmp_path)
    out = io.StringIO()
    code = doctor.run_doctor(None, out=out, **kw)  # no --endpoint / OFFTAKE_ENDPOINT
    assert code == 2
    text = out.getvalue()
    for name in ("dbt version matches the stack pin", "device grant"):
        line = _line_named(text, name)
        assert line.startswith("FAIL")
        assert "no stack endpoint could be resolved" in line
        assert line.endswith("(config)")
