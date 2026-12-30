"""add-ci-runner-topology 5.2: `--via store|api` on the CLI.

Push uploads each artifact through POST /api/artifacts/..., seed GETs first
to keep the no-silent-replace rule, and the state fetch inside `ci run`/
`ci build` degrades on 404 and hard-fails on anything else before dbt runs.
`--via store` stays the default; its behavior is covered by the untouched
existing suites. urlopen is scripted per (method, url).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from offtake import cli, profiles

API = "http://api.test"
MANIFEST_URL = f"{API}/api/artifacts/sample/prod/manifest.json"
RESULTS_URL = f"{API}/api/artifacts/sample/prod/run_results.json"
WRITTEN = (200, {"project": "sample", "env": "prod", "name": "manifest.json", "written": True})
NOT_FOUND = (404, {"error": {"code": "not_found", "message": "artifact not found: 'manifest.json'"}})
MANIFEST = {"metadata": {"project_name": "sample"}, "nodes": {}}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for var in (
        cli.CI_SCHEMA_ENV,
        cli.API_URL_ENV,
        cli.TOKEN_ENV,
        cli.STATE_DIR_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
    ):
        monkeypatch.delenv(var, raising=False)
    yield


class _Resp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _install(monkeypatch: pytest.MonkeyPatch, routes: dict[tuple[str, str], list]):
    """Script urlopen per (method, url); entries pop left-to-right, the last repeats."""
    seen: list = []

    def fake(request, timeout=None):
        seen.append(request)
        key = (request.method or "GET", request.full_url)
        handlers = routes.get(key)
        if not handlers:
            raise AssertionError(f"unexpected request: {key}")
        handler = handlers.pop(0) if len(handlers) > 1 else handlers[0]
        if isinstance(handler, Exception):
            raise handler
        status, body = handler
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        return _Resp(status, body)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return seen


class _DbtRecorder:
    def __init__(self, results=(0,)) -> None:
        self.results = list(results)
        self.calls: list = []

    def __call__(self, args, cwd=None):
        self.calls.append(args)
        return self.results.pop(0) if self.results else 0


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "target").mkdir(parents=True)
    (proj / "dbt_project.yml").write_text("name: sample\n")
    return proj


def _with_target_artifacts(project: Path, manifest: dict = MANIFEST) -> None:
    (project / "target" / "manifest.json").write_text(json.dumps(manifest))
    (project / "target" / "run_results.json").write_text(json.dumps({"results": []}))


def _recorder(monkeypatch, results=(0,)) -> _DbtRecorder:
    rec = _DbtRecorder(results)
    monkeypatch.setattr(cli, "_run_dbt", rec)
    return rec


# --- flags ------------------------------------------------------------------


def test_via_defaults_to_store():
    parsed = [
        cli.build_parser().parse_args(["ci", "run", "--pr", "7"]),
        cli.build_parser().parse_args(["ci", "build"]),
        cli.build_parser().parse_args(["artifacts", "push"]),
        cli.build_parser().parse_args(["artifacts", "seed-state", "--file", "m.json"]),
    ]
    assert [args.via for args in parsed] == ["store", "store", "store", "store"]


# --- artifacts push --via api -----------------------------------------------


def test_push_via_api_posts_each_artifact(monkeypatch, project: Path, capsys):
    _with_target_artifacts(project)
    seen = _install(monkeypatch, {
        ("POST", MANIFEST_URL): [WRITTEN],
        ("POST", RESULTS_URL): [(200, {"project": "sample", "env": "prod", "name": "run_results.json",
                                       "written": True})],
    })
    rc = cli.main(["artifacts", "push", "--project", str(project), "--env", "prod",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_OK
    assert [request.full_url for request in seen] == [MANIFEST_URL, RESULTS_URL]  # manifest first
    assert json.loads(seen[0].data) == MANIFEST
    assert f"uploaded {MANIFEST_URL}" in capsys.readouterr().err


def test_push_via_api_foreign_manifest_rejected_with_envelope(monkeypatch, project: Path, capsys):
    _with_target_artifacts(project, manifest={"metadata": {"project_name": "other"}})
    seen = _install(monkeypatch, {
        ("POST", MANIFEST_URL): [(400, {"error": {"code": "invalid_request",
                                                   "message": "manifest metadata.project_name 'other' "
                                                              "does not match 'sample'"}})],
    })
    rc = cli.main(["artifacts", "push", "--project", str(project), "--env", "prod",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_CONFIG
    assert "does not match 'sample'" in capsys.readouterr().err  # envelope message printed
    assert len(seen) == 1  # rejected before run_results.json was attempted


def test_push_via_api_transport_failure_exits_2(monkeypatch, project: Path, capsys):
    _with_target_artifacts(project)
    _install(monkeypatch, {("POST", MANIFEST_URL): [urllib.error.URLError("connection refused")]})
    rc = cli.main(["artifacts", "push", "--project", str(project), "--env", "prod",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_CONFIG
    assert "connection refused" in capsys.readouterr().err


def test_push_via_api_requires_a_built_manifest(monkeypatch, project: Path, capsys):
    seen = _install(monkeypatch, {})
    rc = cli.main(["artifacts", "push", "--project", str(project), "--env", "prod",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_CONFIG
    assert "run a dbt build first" in capsys.readouterr().err  # same rule as the store path
    assert seen == []


# --- artifacts seed-state --via api -----------------------------------------


def _seed_args(project: Path, *extra: str) -> list[str]:
    manifest = project / "incoming.json"
    if not manifest.exists():
        manifest.write_text(json.dumps(MANIFEST))
    return ["artifacts", "seed-state", "--project", str(project), "--file", str(manifest),
            "--env", "prod", "--via", "api", "--api-url", API, *extra]


def test_seed_via_api_existing_without_force_exits_2_writing_nothing(
    monkeypatch, project: Path, capsys
):
    seen = _install(monkeypatch, {("GET", MANIFEST_URL): [(200, MANIFEST)]})
    rc = cli.main(_seed_args(project))
    assert rc == cli.EXIT_CONFIG
    assert "--force" in capsys.readouterr().err
    assert [request.method for request in seen] == ["GET"]  # nothing posted


def test_seed_via_api_force_replaces_and_reports_location(monkeypatch, project: Path, capsys):
    seen = _install(monkeypatch, {
        ("GET", MANIFEST_URL): [(200, MANIFEST)],
        ("POST", MANIFEST_URL): [WRITTEN],
    })
    rc = cli.main(_seed_args(project, "--force"))
    assert rc == cli.EXIT_OK
    assert [request.method for request in seen] == ["GET", "POST"]
    assert json.loads(seen[1].data) == MANIFEST
    assert f"seeded {MANIFEST_URL}" in capsys.readouterr().err


def test_seed_via_api_absent_writes_and_reports_location(monkeypatch, project: Path, capsys):
    _install(monkeypatch, {
        ("GET", MANIFEST_URL): [NOT_FOUND],
        ("POST", MANIFEST_URL): [WRITTEN],
    })
    rc = cli.main(_seed_args(project))
    assert rc == cli.EXIT_OK
    assert f"seeded {MANIFEST_URL}" in capsys.readouterr().err


def test_seed_via_api_transport_failure_exits_2(monkeypatch, project: Path, capsys):
    seen = _install(monkeypatch, {("GET", MANIFEST_URL): [urllib.error.URLError("unreachable")]})
    rc = cli.main(_seed_args(project, "--force"))
    assert rc == cli.EXIT_CONFIG
    assert "unreachable" in capsys.readouterr().err
    assert [request.method for request in seen] == ["GET"]


def test_seed_via_api_server_rejection_prints_envelope(monkeypatch, project: Path, capsys):
    _install(monkeypatch, {
        ("GET", MANIFEST_URL): [NOT_FOUND],
        ("POST", MANIFEST_URL): [(400, {"error": {"code": "invalid_request",
                                                   "message": "manifest metadata.project_name "
                                                              "does not match 'sample'"}})],
    })
    rc = cli.main(_seed_args(project))
    assert rc == cli.EXIT_CONFIG
    assert "does not match 'sample'" in capsys.readouterr().err


# --- state fetch inside ci run / ci build -----------------------------------


def test_build_via_api_fetches_prod_manifest(monkeypatch, project: Path, capsys):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {("GET", MANIFEST_URL): [(200, MANIFEST)]})
    rc = cli.main(["ci", "build", "--project", str(project), "--execution", "local",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_OK
    build = rec.calls[-1]
    assert build[0] == "build"
    assert "--defer" in build and "--state" in build
    state_dir = Path(build[build.index("--state") + 1])
    assert json.loads((state_dir / "manifest.json").read_text()) == MANIFEST


def test_build_via_api_404_degrades_to_full_build(monkeypatch, project: Path, capsys):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {("GET", MANIFEST_URL): [NOT_FOUND]})
    rc = cli.main(["ci", "build", "--project", str(project), "--execution", "local",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_OK
    build = rec.calls[-1]
    assert "--defer" not in build and "--state" not in build  # existing full-build degradation
    assert "no prod manifest" in capsys.readouterr().err


def test_build_via_api_transport_failure_exits_2_without_running_dbt(
    monkeypatch, project: Path, capsys
):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {("GET", MANIFEST_URL): [urllib.error.URLError("api down")]})
    rc = cli.main(["ci", "build", "--project", str(project), "--execution", "local",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_CONFIG
    assert "api down" in capsys.readouterr().err
    assert rec.calls == []  # dbt never ran


def test_build_via_api_http_error_exits_2_without_running_dbt(monkeypatch, project: Path, capsys):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {("GET", MANIFEST_URL): [(503, {"error": {"code": "unavailable",
                                                                    "message": "warehouse down"}})]})
    rc = cli.main(["ci", "build", "--project", str(project), "--execution", "local",
                   "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_CONFIG
    assert "warehouse down" in capsys.readouterr().err
    assert rec.calls == []


def test_ci_run_via_api_feeds_the_fetched_state_to_the_build(monkeypatch, project: Path):
    rec = _recorder(monkeypatch)
    seen = _install(monkeypatch, {("GET", MANIFEST_URL): [(200, MANIFEST)]})
    rc = cli.main(["ci", "run", "--pr", "7", "--project", str(project),
                   "--execution", "local", "--via", "api", "--api-url", API])
    assert rc == cli.EXIT_OK
    assert [call[0] for call in rec.calls] == ["lint", "deps", "parse", "build"]
    build = rec.calls[-1]
    assert "--defer" in build and "--state" in build
    assert [request.full_url for request in seen] == [MANIFEST_URL]
