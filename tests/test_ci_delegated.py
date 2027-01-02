"""add-ci-runner-topology 4.3: the delegated client path.

Source packing (D3 exclusions, deterministic, sha256), the create payload,
poll-to-terminal with bounded transient failures, exit-code parity against
the same inputs run locally, `target/ci-run.json` write/no-write, and the
no-fallback rules for explicit `delegated` and for `auto` after a ready
probe. urlopen is scripted per (method, url); no network, no dbt.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from offtake import cli, profiles

API = "http://api.test"
TOPOLOGY_URL = f"{API}/api/ci/topology"
CREATE_URL = f"{API}/api/ci/runs"
RUN_ID = "ci_0123456789abcdef01234567"
STATUS_URL = f"{CREATE_URL}/{RUN_ID}"

READY = (200, {"runner_available": True, "warehouse_reachable": True, "heartbeat_at": "2026-12-31T00:00:00+00:00"})
QUEUED = (201, {"v": 1, "run_id": RUN_ID, "pr": 7, "schema": "offtake_ci_7", "status": "queued"})


def _terminal(status: str, exit_code: int | None) -> tuple[int, dict]:
    return 200, {"v": 1, "run_id": RUN_ID, "status": status, "exit_code": exit_code, "pr": 7,
                 "schema": "offtake_ci_7", "queued_at": "t", "started_at": "t", "finished_at": "t"}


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
    monkeypatch.setattr(cli, "CI_POLL_INTERVAL_S", 0)
    return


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


@pytest.fixture
def project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "models").mkdir(parents=True)
    (proj / "dbt_project.yml").write_text("name: sample\n")
    (proj / "models" / "a.sql").write_text("select 1\n")
    return proj


def _recorder(monkeypatch, results=(0,)) -> _DbtRecorder:
    rec = _DbtRecorder(results)
    monkeypatch.setattr(cli, "_run_dbt", rec)
    return rec


def _args(project: Path, tmp_path: Path, *extra: str) -> list[str]:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return [
        "ci", "run", "--pr", "7",
        "--project", str(project),
        "--state-dir", str(state),
        "--api-url", API,
        *extra,
    ]


def _ready_chain(created=QUEUED, terminal=None) -> dict:
    routes = {("GET", TOPOLOGY_URL): [READY], ("POST", CREATE_URL): [created]}
    if terminal is not None:
        routes[("GET", STATUS_URL)] = [terminal]
    return routes


# --- create payload (design D3) ---------------------------------------------


def test_create_payload_carries_the_versioned_contract(monkeypatch, project: Path, tmp_path: Path):
    _recorder(monkeypatch)
    seen = _install(monkeypatch, _ready_chain(terminal=_terminal("passed", 0)))
    rc = cli.main(_args(project, tmp_path, "--execution", "delegated", "--skip-lint", "--select", "tag:ci",
                        "--full-refresh"))
    assert rc == cli.EXIT_OK
    create = next(request for request in seen if request.method == "POST")
    payload = json.loads(create.data)
    assert payload["v"] == 1
    assert payload["pr"] == 7
    assert payload["command"] == "run"
    assert payload["select"] == "tag:ci"
    assert payload["full_refresh"] is True
    assert payload["skip_lint"] is True
    blob = base64.b64decode(payload["source"]["data"])
    assert hashlib.sha256(blob).hexdigest() == payload["source"]["sha256"]
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        assert set(tar.getnames()) == {"dbt_project.yml", "models/a.sql"}


def test_create_sends_the_bearer_token_when_set(monkeypatch, project: Path, tmp_path: Path):
    monkeypatch.setenv(cli.TOKEN_ENV, "otk_test_token")
    _recorder(monkeypatch)
    seen = _install(monkeypatch, _ready_chain(terminal=_terminal("passed", 0)))
    cli.main(_args(project, tmp_path, "--execution", "delegated"))
    create = next(request for request in seen if request.method == "POST")
    assert create.get_header("Authorization") == "Bearer otk_test_token"


# --- source packing (design D3) ---------------------------------------------


def test_pack_source_applies_exclusions_and_is_deterministic(tmp_path: Path):
    proj = tmp_path / "proj"
    for excluded in (
        ".git/HEAD", "target/manifest.json", "logs/dbt.log", "dbt_packages/pkg/model.sql",
        "dbt_modules/mod.py", "__pycache__/x.pyc", ".venv/bin/python", "warehouse.duckdb",
    ):
        path = proj / excluded
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("excluded\n")
    for kept in ("dbt_project.yml", "models/a.sql", "seeds/data.csv"):
        path = proj / kept
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("kept\n")

    encoded, digest = cli._pack_source(proj)
    blob = base64.b64decode(encoded)
    assert hashlib.sha256(blob).hexdigest() == digest
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        assert set(tar.getnames()) == {"dbt_project.yml", "models/a.sql", "seeds/data.csv"}

    # mtimes vary between checkouts — the packed bytes must not.
    os.utime(proj / "models" / "a.sql", (1_600_000_000, 1_600_000_000))
    assert cli._pack_source(proj)[0] == encoded


# --- exit-code parity across modes ------------------------------------------


@pytest.mark.parametrize(("outcome", "expected"), [("pass", 0), ("fail", 1), ("config", 2)])
def test_exit_code_parity_between_local_and_delegated(
    monkeypatch, project: Path, tmp_path: Path, outcome: str, expected: int
):
    local_results = {"pass": (0, 0, 0, 0), "fail": (0, 0, 0, 1), "config": (None,)}[outcome]
    rec = _recorder(monkeypatch, local_results)
    local_rc = cli.main(_args(project, tmp_path, "--execution", "local"))
    assert local_rc == expected

    if outcome == "config":
        routes = _ready_chain(created=(500, {"error": {"code": "internal", "message": "boom"}}))
    elif outcome == "fail":
        routes = _ready_chain(terminal=_terminal("failed", 1))
    else:
        routes = _ready_chain(terminal=_terminal("passed", 0))
    _install(monkeypatch, routes)
    delegated_rc = cli.main(_args(project, tmp_path, "--execution", "delegated"))
    assert delegated_rc == expected == local_rc
    assert rec.calls  # local half ran dbt; the delegated half is asserted by its exit code


@pytest.mark.parametrize(("status", "exit_code"), [("passed", 0), ("failed", 1), ("error", 2)])
def test_terminal_status_maps_to_exit_code(monkeypatch, project: Path, tmp_path: Path, status, exit_code):
    _recorder(monkeypatch)
    _install(monkeypatch, _ready_chain(terminal=_terminal(status, exit_code)))
    assert cli.main(_args(project, tmp_path, "--execution", "delegated")) == exit_code


# --- target/ci-run.json (design D7) -----------------------------------------


def test_delegated_completion_writes_ci_run_record(monkeypatch, project: Path, tmp_path: Path):
    _recorder(monkeypatch)
    _install(monkeypatch, _ready_chain(terminal=_terminal("failed", 1)))
    assert cli.main(_args(project, tmp_path, "--execution", "delegated")) == cli.EXIT_DBT_FAIL
    record = json.loads((project / "target" / "ci-run.json").read_text())
    assert record == {"v": 1, "run_id": RUN_ID, "pr": 7, "command": "run", "status": "failed", "exit_code": 1}


def test_local_mode_never_writes_ci_run_record(monkeypatch, project: Path, tmp_path: Path):
    _recorder(monkeypatch)
    assert cli.main(_args(project, tmp_path, "--execution", "local")) == cli.EXIT_OK
    assert not (project / "target" / "ci-run.json").exists()


# --- polling: transient recovery, bounded failure ---------------------------


def test_transient_poll_failure_recovers(monkeypatch, project: Path, tmp_path: Path, capsys):
    _recorder(monkeypatch)
    _install(monkeypatch, {
        ("GET", TOPOLOGY_URL): [READY],
        ("POST", CREATE_URL): [QUEUED],
        ("GET", STATUS_URL): [
            urllib.error.URLError("blip"),
            _terminal("running", None),
            _terminal("passed", 0),
        ],
    })
    assert cli.main(_args(project, tmp_path, "--execution", "delegated")) == cli.EXIT_OK
    err = capsys.readouterr().err
    assert "transient poll failure 1/3" in err
    assert (project / "target" / "ci-run.json").exists()


def test_persistent_poll_failure_exits_2(monkeypatch, project: Path, tmp_path: Path, capsys):
    _recorder(monkeypatch)
    _install(monkeypatch, {
        ("GET", TOPOLOGY_URL): [READY],
        ("POST", CREATE_URL): [QUEUED],
        ("GET", STATUS_URL): [urllib.error.URLError("down")],
    })
    rc = cli.main(_args(project, tmp_path, "--execution", "delegated"))
    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "transient poll failure 3/3" in err
    assert "giving up on delegated run" in err
    assert "down" in err  # the failure itself is printed
    assert not (project / "target" / "ci-run.json").exists()  # never reached a terminal state


# --- no-fallback rules ------------------------------------------------------


def test_explicit_delegated_with_stack_down_exits_2_without_fallback(
    monkeypatch, project: Path, tmp_path: Path, capsys
):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {("GET", TOPOLOGY_URL): [urllib.error.URLError(ConnectionRefusedError(111, "refused"))]})
    rc = cli.main(_args(project, tmp_path, "--execution", "delegated"))
    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "stack not ready" in err
    assert "unreachable" in err  # the transport failure is printed
    assert rec.calls == []  # no silent fallback to local execution


@pytest.mark.parametrize("execution", ["delegated", "auto"])
def test_create_failure_exits_2_without_fallback(monkeypatch, project: Path, tmp_path: Path, capsys, execution):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {
        ("GET", TOPOLOGY_URL): [READY],
        ("POST", CREATE_URL): [(500, {"error": {"code": "internal", "message": "runner exploded"}})],
    })
    rc = cli.main(_args(project, tmp_path, "--execution", execution))
    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "runner exploded" in err  # envelope message printed
    assert rec.calls == []
    if execution == "auto":
        assert "auto -> local" not in err  # ready probe decided; no silent local fallback
    assert not (project / "target" / "ci-run.json").exists()


def test_delegated_build_resolves_pr_identity(monkeypatch, project: Path, tmp_path: Path):
    _recorder(monkeypatch)
    seen = _install(monkeypatch, _ready_chain(terminal=_terminal("passed", 0)))
    rc = cli.main([
        "ci", "build", "--project", str(project), "--api-url", API,
        "--execution", "delegated", "--pr", "7",
    ])
    assert rc == cli.EXIT_OK
    create = json.loads(next(request for request in seen if request.method == "POST").data)
    assert create["command"] == "build"
    assert create["pr"] == 7
    assert "skip_lint" not in create  # a build carries no lint phase


def test_delegated_build_without_pr_identity_exits_2_before_creating(
    monkeypatch, project: Path, tmp_path: Path, capsys
):
    _recorder(monkeypatch)
    seen = _install(monkeypatch, {("GET", TOPOLOGY_URL): [READY]})
    rc = cli.main(["ci", "build", "--project", str(project), "--api-url", API, "--execution", "delegated"])
    assert rc == cli.EXIT_CONFIG
    assert "needs a PR number" in capsys.readouterr().err
    assert [request.method for request in seen] == ["GET"]  # probe only — nothing created


def test_delegated_build_derives_pr_from_ci_schema_env(monkeypatch, project: Path, tmp_path: Path):
    monkeypatch.setenv(cli.CI_SCHEMA_ENV, "offtake_ci_9")
    _recorder(monkeypatch)
    seen = _install(monkeypatch, _ready_chain(terminal=_terminal("passed", 0)))
    rc = cli.main(["ci", "build", "--project", str(project), "--api-url", API, "--execution", "delegated"])
    assert rc == cli.EXIT_OK
    create = json.loads(next(request for request in seen if request.method == "POST").data)
    assert create["pr"] == 9
