import os
from pathlib import Path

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
    from offtake import profiles

    for var in (
        cli.CI_SCHEMA_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
        profiles.DUCKDB_PATH_ENV,
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    for var in (cli.CI_SCHEMA_ENV, profiles.DEV_PATH_ENV, profiles.DEV_SCHEMA_ENV):
        monkeypatch.delenv(var, raising=False)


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
    assert cmd[0] == "build"
    assert "--write-catalog" in cmd
    assert "--defer" in cmd
    assert cmd[cmd.index("--state") + 1] == str(tmp_path)
    assert cmd[cmd.index("--select") + 1] == "state:modified+"


def test_build_without_state_falls_back_to_full_build(monkeypatch, tmp_path, capsys):
    rec = _patch(monkeypatch)
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", str(tmp_path / "missing")])
    assert rc == 0
    (cmd,) = rec.calls
    assert "--state" not in cmd and "--defer" not in cmd and "--select" not in cmd
    err = capsys.readouterr().err
    assert "state comparison" in err
    assert str(tmp_path / "missing") in err  # warning names the missing manifest location


def test_build_explicit_select_wins(monkeypatch, tmp_path):
    (tmp_path / "manifest.json").write_text("{}")
    rec = _patch(monkeypatch)
    cli.main(
        ["ci", "build", "--project", "p", "--state-dir", str(tmp_path), "--select", "my_model+"]
    )
    cmd = rec.calls[0]
    assert "--defer" in cmd
    assert cmd[cmd.index("--state") + 1] == str(tmp_path)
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


def _docs_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "p"
    (project / "target").mkdir(parents=True)
    return project, project / "target" / "run_results.json"


def test_docs_build_restores_run_results_on_success(monkeypatch, tmp_path: Path):
    project, results = _docs_project(tmp_path)
    original = '{"results": [{"name": "my_model"}]}'
    results.write_text(original)

    def clobbering_dbt(args, cwd):
        results.write_text('{"metadata": {"command": "compile"}, "results": []}')
        return 0

    monkeypatch.setattr(cli, "_run_dbt", clobbering_dbt)
    assert cli.main(["docs", "build", "--project", str(project)]) == cli.EXIT_OK
    assert results.read_text() == original


def test_docs_build_restores_run_results_on_failure(monkeypatch, tmp_path: Path):
    project, results = _docs_project(tmp_path)
    original = '{"results": [{"name": "my_model"}]}'
    results.write_text(original)

    def clobbering_dbt(args, cwd):
        results.write_text('{"metadata": {"command": "compile"}, "results": []}')
        return 1

    monkeypatch.setattr(cli, "_run_dbt", clobbering_dbt)
    assert cli.main(["docs", "build", "--project", str(project)]) == cli.EXIT_DBT_FAIL
    assert results.read_text() == original


def test_docs_build_without_prior_results_keeps_dbts_file(monkeypatch, tmp_path: Path):
    project, results = _docs_project(tmp_path)

    def clobbering_dbt(args, cwd):
        results.write_text('{"metadata": {"command": "compile"}, "results": []}')
        return 0

    monkeypatch.setattr(cli, "_run_dbt", clobbering_dbt)
    assert cli.main(["docs", "build", "--project", str(project)]) == cli.EXIT_OK
    assert results.is_file()  # nothing to restore: dbt's own file stands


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


# --- dev identity (design D1) ----------------------------------------------


def test_dev_identity_workspace_env_exported_before_dbt(monkeypatch, tmp_path):
    from offtake import profiles

    duckdb = tmp_path / "warehouse" / "offtake.duckdb"
    monkeypatch.setenv(profiles.DUCKDB_PATH_ENV, str(duckdb))
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")
    rec = _patch(monkeypatch)
    assert cli.main(["ci", "prepare", "--project", "p"]) == cli.EXIT_OK
    assert rec.calls  # dbt ran with the derived env in place
    expected_path = str(duckdb.parent / "dev" / "allen.duckdb")
    assert os.environ[profiles.DEV_PATH_ENV] == expected_path
    assert os.environ[profiles.DEV_SCHEMA_ENV] == "dbt_allen"
    assert (duckdb.parent / "dev").is_dir()  # created for the first build


def test_dev_identified_run_cannot_target_prod(monkeypatch, tmp_path):
    from offtake import profiles

    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")
    rec = _patch(monkeypatch)
    rc = cli.main(
        ["ci", "build", "--project", "p", "--target", "prod", "--state-dir", str(tmp_path)]
    )
    assert rc == cli.EXIT_CONFIG
    assert rec.calls == []  # rejected before any orchestrator/dbt state change


def test_no_dev_identity_leaves_target_behavior_unchanged(monkeypatch):
    rec = _patch(monkeypatch)
    cli.main(["ci", "prepare", "--project", "p", "--target", "prod"])
    assert rec.calls[0] == ["deps", *_common_args(), "--target", "prod"]


def _make_build_project(tmp_path):
    proj = tmp_path / "proj"
    (proj / "target").mkdir(parents=True)
    (proj / "target" / "manifest.json").write_text("{}")
    (proj / "target" / "run_results.json").write_text("{}")
    return proj


def test_dev_identified_build_persists_artifacts_under_dev_key(monkeypatch, tmp_path):
    from offtake import artifacts, profiles

    store = tmp_path / "store"
    proj = _make_build_project(tmp_path)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")
    _patch(monkeypatch)

    rc = cli.main(["ci", "build", "--project", str(proj), "--state-dir", str(tmp_path / "no-state")])

    assert rc == cli.EXIT_OK
    assert (store / proj.name / "dev-allen" / "manifest.json").is_file()
    assert (store / proj.name / "dev-allen" / "run_results.json").is_file()


def test_build_without_identity_writes_no_artifacts(monkeypatch, tmp_path):
    from offtake import artifacts

    store = tmp_path / "store"
    proj = _make_build_project(tmp_path)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    _patch(monkeypatch)

    rc = cli.main(["ci", "build", "--project", str(proj), "--state-dir", str(tmp_path / "no-state")])

    assert rc == cli.EXIT_OK
    assert not (store / proj.name).exists()  # CI/prod keys unchanged: nothing written


def test_dev_identified_build_uploads_under_s3_root(monkeypatch, tmp_path):
    from offtake import artifacts, profiles

    proj = _make_build_project(tmp_path)
    uris = []
    monkeypatch.setattr(
        artifacts,
        "upload_artifacts",
        lambda target_dir, uri: uris.append(uri) or [f"{uri}/manifest.json"],
    )
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")
    _patch(monkeypatch)

    rc = cli.main(["ci", "build", "--project", str(proj), "--state-dir", str(tmp_path / "no-state")])

    assert rc == cli.EXIT_OK
    assert uris == [f"s3://store/root/{proj.name}/dev-allen"]


# --- selection recording (add-lineage-blast-radius, design D1/D6) ----------


def _state_dir(tmp_path, name="state"):
    state = tmp_path / name
    state.mkdir()
    (state / "manifest.json").write_text("{}")
    return state


def test_state_based_build_records_selection(monkeypatch, tmp_path):
    import json

    from offtake import lineage

    state = _state_dir(tmp_path)
    proj = _make_build_project(tmp_path)
    monkeypatch.setattr(
        lineage,
        "_dbt_ls",
        lambda select, *a, **k: ["model.p.a", "model.p.b"]
        if select == "state:modified"
        else ["model.p.a", "model.p.b", "model.p.c"],
    )
    _patch(monkeypatch)

    rc = cli.main(["ci", "build", "--project", str(proj), "--state-dir", str(state)])

    assert rc == cli.EXIT_OK
    payload = json.loads((proj / "target" / "selection.json").read_text())
    assert payload == {
        "modified": ["model.p.a", "model.p.b"],
        "modified_downstream": ["model.p.a", "model.p.b", "model.p.c"],
    }


def test_full_build_records_no_selection(monkeypatch, tmp_path):
    # Spec: a full build persists no selection — even over a leftover from an
    # earlier state-based run (target/ is shared).
    proj = _make_build_project(tmp_path)
    stale = proj / "target" / "selection.json"
    stale.write_text('{"modified": ["model.p.stale"]}')
    _patch(monkeypatch)

    rc = cli.main(
        ["ci", "build", "--project", str(proj), "--state-dir", str(tmp_path / "no-state")]
    )

    assert rc == cli.EXIT_OK
    assert not stale.exists()


def test_selection_record_writes_and_exits_zero(monkeypatch, tmp_path):
    import json

    from offtake import lineage

    state = _state_dir(tmp_path)
    proj = _make_build_project(tmp_path)
    monkeypatch.setattr(
        lineage,
        "_dbt_ls",
        lambda select, *a, **k: ["model.p.a"]
        if select == "state:modified"
        else ["model.p.a", "model.p.b"],
    )

    rc = cli.main(
        ["selection", "record", "--project", str(proj), "--state-dir", str(state)]
    )

    assert rc == cli.EXIT_OK
    payload = json.loads((proj / "target" / "selection.json").read_text())
    assert payload == {
        "modified": ["model.p.a"],
        "modified_downstream": ["model.p.a", "model.p.b"],
    }


def test_selection_record_requires_state_dir(monkeypatch, tmp_path):
    monkeypatch.delenv(cli.STATE_DIR_ENV, raising=False)
    assert (
        cli.main(["selection", "record", "--project", str(tmp_path)])
        == cli.EXIT_CONFIG
    )


def test_selection_record_missing_state_manifest_is_config_error(tmp_path):
    rc = cli.main(
        [
            "selection",
            "record",
            "--project",
            str(tmp_path),
            "--state-dir",
            str(tmp_path / "no-state"),
        ]
    )
    assert rc == cli.EXIT_CONFIG


def test_selection_record_s3_state_is_config_error(tmp_path):
    rc = cli.main(
        [
            "selection",
            "record",
            "--project",
            str(tmp_path),
            "--state-dir",
            "s3://store/prod",
        ]
    )
    assert rc == cli.EXIT_CONFIG


def test_selection_record_dbt_failure_is_config_error(monkeypatch, tmp_path):
    from offtake import lineage

    state = _state_dir(tmp_path)
    proj = _make_build_project(tmp_path)
    monkeypatch.setattr(lineage, "_dbt_ls", lambda *a, **k: None)

    rc = cli.main(
        ["selection", "record", "--project", str(proj), "--state-dir", str(state)]
    )

    assert rc == cli.EXIT_CONFIG
    assert not (proj / "target" / "selection.json").exists()
