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


def _patch(monkeypatch, results=(0,)):
    rec = DbtRecorder(results)
    monkeypatch.setattr(cli, "_run_dbt", rec)
    return rec


def test_prepare_success(monkeypatch):
    rec = _patch(monkeypatch)
    assert cli.main(["ci", "prepare", "--project", "p"]) == 0
    assert rec.calls == [["deps", "--project-dir", "p"], ["parse", "--project-dir", "p"]]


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
    assert rec.calls[0] == ["deps", "--project-dir", "p", "--target", "prod"]


def test_artifact_layout():
    from offtake import artifacts

    root = artifacts.artifacts_root()  # default: volumes/artifacts
    d = artifacts.artifact_dir(root, "sample", "prod")
    assert artifacts.manifest_path(root, "sample", "prod") == d / "manifest.json"
    assert artifacts.run_results_path(root, "sample", "prod") == d / "run_results.json"
