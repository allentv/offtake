import os

import pytest

from offtake import cli


class DbtRecorder:
    """Stands in for cli._run_dbt; records commands, pops scripted results."""

    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, args, cwd):
        self.calls.append(args)
        return self.results.pop(0) if self.results else 0


@pytest.fixture(autouse=True)
def _clean_ci_schema_env(monkeypatch):
    monkeypatch.delenv(cli.CI_SCHEMA_ENV, raising=False)
    yield
    monkeypatch.delenv(cli.CI_SCHEMA_ENV, raising=False)


def _patch(monkeypatch, results=(0,)):
    rec = DbtRecorder(results)
    monkeypatch.setattr(cli, "_run_dbt", rec)
    return rec


def _common_args(project="p"):
    from pathlib import Path

    proj = str(Path(project).resolve())
    return ["--project-dir", proj, "--profiles-dir", proj]


def test_prepare_success(monkeypatch):
    rec = _patch(monkeypatch)
    assert cli.main(["ci", "prepare", "--project", "p"]) == 0
    common = _common_args()
    assert rec.calls == [["deps", *common], ["parse", *common]]


def test_profiles_dir_defaults_to_project_but_is_absolute(monkeypatch):
    rec = _patch(monkeypatch)
    cli.main(["ci", "prepare", "--project", "p"])
    cmd = rec.calls[0]
    project_dir = cmd[cmd.index("--project-dir") + 1]
    profiles_dir = cmd[cmd.index("--profiles-dir") + 1]
    assert project_dir == profiles_dir
    assert project_dir.endswith("/p") and project_dir.startswith("/")  # no doubled path


def test_prepare_parse_failure_is_config_error(monkeypatch):
    _patch(monkeypatch, results=[0, 1])
    assert cli.main(["ci", "prepare", "--project", "p"]) == cli.EXIT_CONFIG


def test_prepare_missing_dbt_is_config_error(monkeypatch):
    _patch(monkeypatch, results=[None])
    assert cli.main(["ci", "prepare", "--project", "p"]) == cli.EXIT_CONFIG


def test_build_with_prod_manifest_uses_state(monkeypatch, tmp_path):
    (tmp_path / "manifest.json").write_text("{}")
    rec = _patch(monkeypatch)
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", str(tmp_path)])
    assert rc == 0
    (cmd,) = rec.calls
    assert "--defer" in cmd
    assert cmd[cmd.index("--state") + 1] == str(tmp_path)
    assert cmd[cmd.index("--select") + 1] == "state:modified+"


def test_build_without_state_falls_back_to_full_build(monkeypatch, tmp_path, capsys):
    rec = _patch(monkeypatch)
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", str(tmp_path / "missing")])
    assert rc == 0
    (cmd,) = rec.calls
    assert "--state" not in cmd and "--defer" not in cmd and "--select" not in cmd
    assert "state comparison" in capsys.readouterr().err


def test_build_explicit_select_wins(monkeypatch, tmp_path):
    (tmp_path / "manifest.json").write_text("{}")
    rec = _patch(monkeypatch)
    cli.main(
        ["ci", "build", "--project", "p", "--state-dir", str(tmp_path), "--select", "my_model+"]
    )
    cmd = rec.calls[0]
    assert cmd[cmd.index("--select") + 1] == "my_model+"


def test_build_failure_is_dbt_fail(monkeypatch, tmp_path):
    _patch(monkeypatch, results=[1])
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", str(tmp_path)])
    assert rc == cli.EXIT_DBT_FAIL


def test_build_missing_dbt_is_config_error(monkeypatch, tmp_path):
    _patch(monkeypatch, results=[None])
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", str(tmp_path)])
    assert rc == cli.EXIT_CONFIG


def test_docs_build_exit_codes(monkeypatch, tmp_path):
    _patch(monkeypatch, results=[0])
    assert cli.main(["docs", "build", "--project", "p"]) == 0
    _patch(monkeypatch, results=[1])
    assert cli.main(["docs", "build", "--project", "p"]) == cli.EXIT_DBT_FAIL
    _patch(monkeypatch, results=[None])
    assert cli.main(["docs", "build", "--project", "p"]) == cli.EXIT_CONFIG


def test_target_flag_forwarded(monkeypatch):
    rec = _patch(monkeypatch)
    cli.main(["ci", "prepare", "--project", "p", "--target", "prod"])
    assert rec.calls[0] == ["deps", *_common_args(), "--target", "prod"]


def test_profiles_dir_override(monkeypatch, tmp_path):
    rec = _patch(monkeypatch)
    cli.main(["ci", "prepare", "--project", "p", "--profiles-dir", str(tmp_path)])
    assert str(tmp_path) in rec.calls[0]


# --- dbt Cloud CI replica: `ci run` / `ci cleanup` -------------------------


def test_ci_run_sets_pr_schema_and_runs_lint_then_prepare_then_build(
    monkeypatch, tmp_path
):
    (tmp_path / "manifest.json").write_text("{}")  # prod state exists -> Cloud flow
    rec = _patch(monkeypatch)
    rc = cli.main(
        ["ci", "run", "--pr", "7", "--project", "p", "--state-dir", str(tmp_path)]
    )
    assert rc == 0
    assert [c[0] for c in rec.calls] == ["lint", "deps", "parse", "build"]
    # schema env is set for the dbt subprocesses (profiles.yml reads it)
    assert os.environ.get(cli.CI_SCHEMA_ENV) == "offtake_ci_7"
    # and the build itself is state-based like the Cloud CI job
    build = rec.calls[3]
    assert build[build.index("--select") + 1] == "state:modified+"


def test_ci_run_skip_lint(monkeypatch, tmp_path):
    rec = _patch(monkeypatch)
    cli.main(["ci", "run", "--pr", "7", "--project", "p", "--skip-lint",
              "--state-dir", str(tmp_path)])
    assert [c[0] for c in rec.calls] == ["deps", "parse", "build"]


def test_ci_run_lint_failure_fails_the_run(monkeypatch, tmp_path):
    rec = _patch(monkeypatch, results=[1])
    rc = cli.main(["ci", "run", "--pr", "7", "--project", "p", "--state-dir", str(tmp_path)])
    assert rc == cli.EXIT_DBT_FAIL
    assert [c[0] for c in rec.calls] == ["lint"]  # stops before building


def test_ci_run_missing_dbt_is_config_error(monkeypatch, tmp_path):
    _patch(monkeypatch, results=[None])
    rc = cli.main(["ci", "run", "--pr", "7", "--project", "p", "--state-dir", str(tmp_path)])
    assert rc == cli.EXIT_CONFIG


def test_ci_cleanup_drops_pr_schema(monkeypatch):
    rec = _patch(monkeypatch)
    rc = cli.main(["ci", "cleanup", "--pr", "7", "--project", "p"])
    assert rc == 0
    (cmd,) = rec.calls
    assert cmd[0] == "run-operation"
    assert cmd[1] == "offtake_drop_ci_schema"
    assert "schema_name: offtake_ci_7" in cmd


def test_ci_cleanup_exit_codes(monkeypatch):
    _patch(monkeypatch, results=[1])
    assert cli.main(["ci", "cleanup", "--pr", "7", "--project", "p"]) == cli.EXIT_DBT_FAIL
    _patch(monkeypatch, results=[None])
    assert cli.main(["ci", "cleanup", "--pr", "7", "--project", "p"]) == cli.EXIT_CONFIG


def test_ci_schema_name():
    assert cli.ci_schema_name(1704) == "offtake_ci_1704"


def test_artifact_layout():
    from offtake import artifacts

    root = artifacts.artifacts_root()  # default: volumes/artifacts
    d = artifacts.artifact_dir(root, "sample", "prod")
    assert artifacts.manifest_path(root, "sample", "prod") == d / "manifest.json"
    assert artifacts.run_results_path(root, "sample", "prod") == d / "run_results.json"
