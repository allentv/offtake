"""add-ci-runner-topology 4.1/4.2: execution-mode flags and the auto probe.

Default-is-auto parsing, `--execution local` never touching the stack, the
probe matrix (ready / timeout / non-200 / malformed / stale-readiness) with
the deciding condition named on stderr, the single-attempt 2 s bound, and
vendor-environment invariance of the decision. No network: urlopen is
scripted per (method, url).
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

from offtake import cli, profiles

API = "http://api.test"
TOPOLOGY_URL = f"{API}/api/ci/topology"
CREATE_URL = f"{API}/api/ci/runs"
RUN_ID = "ci_0123456789abcdef01234567"
STATUS_URL = f"{CREATE_URL}/{RUN_ID}"

READY = (200, {"runner_available": True, "warehouse_reachable": True, "heartbeat_at": "2026-12-31T00:00:00+00:00"})
# a stale heartbeat reads as runner unavailable server-side (topology 2.4)
STALE_READINESS = (200, {"runner_available": False, "warehouse_reachable": True, "heartbeat_at": None})
WAREHOUSE_DOWN = (200, {"runner_available": True, "warehouse_reachable": False, "heartbeat_at": None})

QUEUED = (201, {"v": 1, "run_id": RUN_ID, "pr": 7, "schema": "offtake_ci_7", "status": "queued"})
PASSED = (200, {"v": 1, "run_id": RUN_ID, "status": "passed", "exit_code": 0, "pr": 7, "schema": "offtake_ci_7"})


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    """Deterministic dispatch: no ambient PR schema, API base, identity, or vendor env."""
    for var in (
        cli.CI_SCHEMA_ENV,
        cli.API_URL_ENV,
        cli.TOKEN_ENV,
        cli.STATE_DIR_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
        "GITHUB_ACTIONS",
        "GITLAB_CI",
        "JENKINS_URL",
        "WOODPECKERCI",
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
    """Script urlopen: per (method, url) a handler list popped left-to-right (last repeats).

    A handler is ``(status, dict|bytes)`` or an Exception instance to raise;
    an unrouted request fails the test. Returns the requests seen, in order.
    """
    seen: list = []

    def fake(request, timeout=None):
        seen.append((request, timeout))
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
        elif isinstance(body, str):
            body = body.encode()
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


def _state_dir(tmp_path: Path) -> str:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return str(state)


def _run_args(project: Path, tmp_path: Path, *extra: str) -> list[str]:
    return [
        "ci", "run", "--pr", "7",
        "--project", str(project),
        "--state-dir", _state_dir(tmp_path),
        "--api-url", API,
        *extra,
    ]


# --- 4.1: flags -------------------------------------------------------------


def test_execution_defaults_to_auto():
    for command in (["ci", "run", "--pr", "7"], ["ci", "build"]):
        assert cli.build_parser().parse_args(command).execution == "auto"


def test_explicit_local_never_contacts_the_stack(monkeypatch, project: Path, tmp_path: Path):
    rec = _recorder(monkeypatch)
    seen = _install(monkeypatch, {})  # any HTTP call raises AssertionError
    rc = cli.main(_run_args(project, tmp_path, "--execution", "local"))
    assert rc == cli.EXIT_OK
    assert seen == []  # zero HTTP attempts, even with the stack "down"
    assert [call[0] for call in rec.calls] == ["lint", "deps", "parse", "build"]


def test_auto_ready_stack_delegates_and_runs_no_local_dbt(monkeypatch, project: Path, tmp_path: Path, capsys):
    rec = _recorder(monkeypatch)
    seen = _install(monkeypatch, {
        ("GET", TOPOLOGY_URL): [READY],
        ("POST", CREATE_URL): [QUEUED],
        ("GET", STATUS_URL): [PASSED],
    })
    rc = cli.main(_run_args(project, tmp_path))
    assert rc == cli.EXIT_OK
    assert rec.calls == []  # delegated: dbt never ran on this runner
    assert "auto -> delegated (runner available and warehouse reachab" in capsys.readouterr().err
    requests = [request for request, _ in seen]
    assert [request.full_url for request in requests] == [TOPOLOGY_URL, CREATE_URL, STATUS_URL]


def test_auto_probe_is_single_attempt_with_two_second_bound(monkeypatch, project: Path, tmp_path: Path):
    _recorder(monkeypatch)
    seen = _install(monkeypatch, {("GET", TOPOLOGY_URL): [STALE_READINESS]})
    cli.main(_run_args(project, tmp_path))
    topology = [(request, timeout) for request, timeout in seen if request.full_url == TOPOLOGY_URL]
    assert len(topology) == 1  # one bounded attempt — no retry loop
    assert topology[0][1] == 2.0  # spec: default timeout 2 s


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        pytest.param(
            urllib.error.URLError(TimeoutError("timed out")),
            "auto -> local (probe timed out after 2s)",
            id="timeout",
        ),
        pytest.param(
            urllib.error.HTTPError(TOPOLOGY_URL, 503, "Service Unavailable", Message(), io.BytesIO(b"")),
            "auto -> local (probe got HTTP 503)",
            id="non-200",
        ),
        pytest.param(
            urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
            "auto -> local (stack unreachable",
            id="unreachable",
        ),
        pytest.param((200, {"heartbeat_at": None}), "auto -> local (probe body missing readiness fields)", id="missing-fields"),
        pytest.param((200, "<html>not json</html>"), "auto -> local (probe body was not JSON)", id="malformed-body"),
        pytest.param(STALE_READINESS, "auto -> local (runner unavailable)", id="stale-readiness"),
        pytest.param(WAREHOUSE_DOWN, "auto -> local (warehouse unreachable)", id="warehouse-unreachable"),
    ],
)
def test_auto_falls_back_to_local_naming_the_deciding_condition(
    monkeypatch, project: Path, tmp_path: Path, capsys, handler, expected
):
    rec = _recorder(monkeypatch)
    _install(monkeypatch, {("GET", TOPOLOGY_URL): [handler]})
    rc = cli.main(_run_args(project, tmp_path))
    assert rc == cli.EXIT_OK  # local execution, as before the change
    err = capsys.readouterr().err
    assert expected in err
    assert err.count("auto -> local") == 1  # exactly one line names the condition
    assert [call[0] for call in rec.calls] == ["lint", "deps", "parse", "build"]


# --- 4.2: vendor invariance -------------------------------------------------

VENDOR_ENVIRONMENTS = [
    {"GITHUB_ACTIONS": "true"},
    {"GITLAB_CI": "true"},
    {"JENKINS_URL": "https://jenkins.example"},
    {"WOODPECKERCI": "true"},
]


@pytest.mark.parametrize("vendor_env", VENDOR_ENVIRONMENTS)
def test_auto_decision_is_identical_across_ci_vendors(
    monkeypatch, project: Path, tmp_path: Path, capsys, vendor_env: dict[str, str]
):
    rec = _recorder(monkeypatch)
    for key, value in vendor_env.items():
        monkeypatch.setenv(key, value)

    # One stack state: runner up but warehouse probe failed → local.
    _install(monkeypatch, {("GET", TOPOLOGY_URL): [WAREHOUSE_DOWN]})
    rc_local = cli.main(_run_args(project, tmp_path))
    err_local = capsys.readouterr().err
    assert rc_local == cli.EXIT_OK
    assert "auto -> local (warehouse unreachable)" in err_local
    local_calls = len(rec.calls)  # local fallback ran dbt, as before the change

    # The same workspace with a ready stack → delegated.
    _install(monkeypatch, {
        ("GET", TOPOLOGY_URL): [READY],
        ("POST", CREATE_URL): [QUEUED],
        ("GET", STATUS_URL): [PASSED],
    })
    rc_delegated = cli.main(_run_args(project, tmp_path))
    err_delegated = capsys.readouterr().err
    assert rc_delegated == cli.EXIT_OK
    assert "auto -> delegated (runner available and warehouse reachable)" in err_delegated
    assert len(rec.calls) == local_calls  # the delegated decision added no local dbt
