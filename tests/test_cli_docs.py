"""``offtake docs build``: run_results.json restoration (snapshot contract D4)
and the ``$OFFTAKE_DOCS_DIR`` publish (add-docs-publish D1-D4)."""

from pathlib import Path

import pytest

from offtake import cli


@pytest.fixture(autouse=True)
def _clean_docs_dir_env(monkeypatch):
    monkeypatch.delenv(cli.DOCS_DIR_ENV, raising=False)
    return


def _patch_dbt(monkeypatch, results=(0,)) -> None:
    """Stand in for cli._run_dbt; pops scripted results, defaults to 0."""
    queue = list(results)
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: queue.pop(0) if queue else 0)


def test_docs_build_exit_codes(monkeypatch, tmp_path):
    _patch_dbt(monkeypatch, results=[0])
    assert cli.main(["docs", "build", "--project", "p"]) == 0
    _patch_dbt(monkeypatch, results=[1])
    assert cli.main(["docs", "build", "--project", "p"]) == cli.EXIT_DBT_FAIL
    _patch_dbt(monkeypatch, results=[None])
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


# --- docs publish: $OFFTAKE_DOCS_DIR (add-docs-publish D1-D4) -------------


def test_docs_build_without_docs_dir_is_noop(monkeypatch, tmp_path: Path, capsys):
    project, _ = _docs_project(tmp_path)
    (project / "target" / "index.html").write_text("<html>fresh</html>")
    dest = tmp_path / "served-docs"
    monkeypatch.delenv(cli.DOCS_DIR_ENV, raising=False)
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: 0)

    assert cli.main(["docs", "build", "--project", str(project)]) == cli.EXIT_OK
    assert not dest.exists()  # unset variable: no publish side effect at all


def test_docs_build_publish_replaces_stale_site(monkeypatch, tmp_path: Path, capsys):
    project, _ = _docs_project(tmp_path)
    (project / "target" / "index.html").write_text("<html>fresh</html>")
    (project / "target" / "assets").mkdir()
    (project / "target" / "assets" / "new.css").write_text("body{}")
    dest = tmp_path / "served-docs"
    (dest / "assets").mkdir(parents=True)
    (dest / "stale.html").write_text("old")  # removed page from a previous publish
    (dest / "assets" / "old-hash.css").write_text("old")  # stale asset hash
    monkeypatch.setenv(cli.DOCS_DIR_ENV, str(dest))
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: 0)

    assert cli.main(["docs", "build", "--project", str(project)]) == cli.EXIT_OK
    assert (dest / "index.html").read_text() == "<html>fresh</html>"
    assert (dest / "assets" / "new.css").is_file()
    assert not (dest / "stale.html").exists()
    assert not (dest / "assets" / "old-hash.css").exists()
    assert "published docs site" in capsys.readouterr().err


def test_docs_build_publish_failure_is_config_error(monkeypatch, tmp_path: Path, capsys):
    project, _ = _docs_project(tmp_path)
    (project / "target" / "index.html").write_text("<html>fresh</html>")
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("a file, so mkdir under it must fail")  # deterministic OSError
    dest = blocker / "served-docs"
    monkeypatch.setenv(cli.DOCS_DIR_ENV, str(dest))
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: 0)

    rc = cli.main(["docs", "build", "--project", str(project)])
    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert str(dest) in err  # names the offending directory
    assert cli.DOCS_DIR_ENV in err  # and the variable to fix


def test_docs_build_dbt_failure_does_not_publish(monkeypatch, tmp_path: Path, capsys):
    project, _ = _docs_project(tmp_path)
    (project / "target" / "index.html").write_text("<html>fresh</html>")
    dest = tmp_path / "served-docs"
    (dest / "previous.html").mkdir(parents=True)  # site served before the failed run
    monkeypatch.setenv(cli.DOCS_DIR_ENV, str(dest))
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: 1)

    assert cli.main(["docs", "build", "--project", str(project)]) == cli.EXIT_DBT_FAIL
    assert (dest / "previous.html").is_dir()  # served site untouched
    assert not (dest / "index.html").exists()
