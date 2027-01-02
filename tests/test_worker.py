"""add-ci-runner-topology 3.1-3.3: the runner worker — claim, execute, lifecycle.

No real dbt anywhere: ``cli._run_dbt`` is replaced by a recorder, the
warehouse probe is injected, and every filesystem lands under tmp_path.
"""

from __future__ import annotations

import base64
import io
import json
import os
import tarfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from offtake import artifacts, cli, lineage, profiles, worker, worker_store

RUN_ID = "ci_0123456789abcdef01234567"
QUEUED_AT = "2026-12-31T10:00:00+00:00"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Deterministic dispatch: no ambient schema, profiles, state, identity, or overrides."""
    for var in (
        cli.CI_SCHEMA_ENV,
        cli.PROFILES_DIR_ENV,
        cli.STATE_DIR_ENV,
        cli.PROJECT_DIR_ENV,
        cli.TARGET_ENV,
        worker.MOUNT_ENV,
        worker.WORKSPACE_ROOT_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
        profiles.DUCKDB_PATH_ENV,
    ):
        monkeypatch.delenv(var, raising=False)
    # Store root pinned to a local empty dir: the state-less tests must never
    # reach an ambient s3:// root.
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    yield
    for var in (cli.CI_SCHEMA_ENV, profiles.DEV_PATH_ENV, profiles.DEV_SCHEMA_ENV):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _fake_state_diff(monkeypatch: pytest.MonkeyPatch):
    """``dbt ls`` state diff without a real dbt (record_selection's only subprocess)."""
    monkeypatch.setattr(lineage, "_dbt_ls", lambda *a, **k: ["model.demo.a"])


@pytest.fixture
def mount(tmp_path: Path) -> Path:
    return tmp_path / "mount"


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    return tmp_path / "workspaces"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "models").mkdir(parents=True)
    (proj / "dbt_project.yml").write_text("name: demo\nversion: 1.0\n")
    (proj / "models" / "a.sql").write_text("select 1 as id\n")
    return proj


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Prod manifest on OFFTAKE_STATE_DIR: what makes the run state-based."""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "manifest.json").write_text("{}")
    monkeypatch.setenv(cli.STATE_DIR_ENV, str(state_dir))
    return state_dir


@pytest.fixture
def profiles_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The stack-held profiles (D4): OFFTAKE_PROFILES_DIR, as compose sets it."""
    prof = tmp_path / "prof"
    prof.mkdir()
    monkeypatch.setenv(cli.PROFILES_DIR_ENV, str(prof))
    return prof


class DbtRecorder:
    """Stands in for cli._run_dbt: records argv, prints like dbt, scripts results."""

    def __init__(self, results: tuple[int, ...] = (0,), on_call: Callable[[list[str], Path], None] | None = None):
        self.results = list(results)
        self.calls: list[list[str]] = []
        self.schemas: list[str | None] = []
        self.on_call = on_call

    def __call__(self, args: list[str], cwd: Path) -> int:
        self.calls.append(list(args))
        self.schemas.append(os.environ.get(cli.CI_SCHEMA_ENV))
        print(f"dbt {' '.join(args)}")  # what the phase log must capture
        if args and args[0] == "build":
            target = cwd / "target"
            target.mkdir(exist_ok=True)
            (target / "run_results.json").write_text(
                json.dumps({"results": [{"unique_id": "model.demo.a", "status": "fail", "message": None}]})
            )
            (target / "manifest.json").write_text(
                json.dumps({"metadata": {"project_name": "demo"}, "child_map": {"model.demo.a": ["model.demo.b"]}})
            )
        if self.on_call is not None:
            self.on_call(args, cwd)
        return self.results.pop(0) if self.results else 0


def _stage(mount: Path, project: Path, *, command: str = "run", pr: int = 7, run_id: str = RUN_ID, **fields) -> dict:
    """Reproduce exactly what POST /api/ci/runs stages: run.json + source.tar.gz."""
    encoded, _digest = cli._pack_source(project)
    run_dir = mount / "runs" / "ci" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "source.tar.gz").write_bytes(base64.b64decode(encoded))
    record: dict[str, Any] = {
        "v": 1,
        "run_id": run_id,
        "pr": pr,
        "command": command,
        "select": None,
        "full_refresh": False,
        "skip_lint": False,
        "schema": f"offtake_ci_{pr}",
        "status": "queued",
        "exit_code": None,
        "queued_at": QUEUED_AT,
        "started_at": None,
        "finished_at": None,
    }
    record.update(fields)
    (run_dir / "run.json").write_text(json.dumps(record))
    return record


def _record(mount: Path, run_id: str = RUN_ID) -> dict:
    return json.loads((mount / "runs" / "ci" / run_id / "run.json").read_text())


def _fake_probe() -> bool:
    return True


# --- 3.1: claim, heartbeat, probe TTL, wiring --------------------------------


def test_claim_is_single_winner(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "ci" / "ci_claim0000000000000000000000"
    run_dir.mkdir(parents=True)
    assert worker_store.claim(tmp_path, run_dir.name, "worker-1") is True
    assert worker_store.claim(tmp_path, run_dir.name, "worker-2") is False  # the O_EXCL loser skips
    assert (run_dir / "run.lock").is_file()


def test_s3_claim_is_write_then_read_back(fake_s3) -> None:
    root = "s3://runner-bucket/ci"
    assert worker_store.claim(root, "ci_x", "worker-1") is True
    assert worker_store.claim(root, "ci_x", "worker-2") is False  # token read-back lost
    assert worker_store.claim(root, "ci_y", "worker-2") is True  # a fresh lock wins


def test_drain_executes_only_unlocked_queued_runs(
    monkeypatch: pytest.MonkeyPatch, mount: Path, workspace_root: Path, project: Path
) -> None:
    run_a = "ci_" + "a" * 24
    _stage(mount, project, run_id=run_a)
    locked = "ci_" + "b" * 24
    _stage(mount, project, run_id=locked)
    (mount / "runs" / "ci" / locked / "run.lock").touch()  # another worker holds it
    running = "ci_" + "c" * 24
    _stage(mount, project, run_id=running, status="running")
    rec = DbtRecorder()
    monkeypatch.setattr(cli, "_run_dbt", rec)

    assert worker.run(mount, workspace_root, once=True, probe=_fake_probe) == cli.EXIT_OK
    assert [call[0] for call in rec.calls] == ["lint", "deps", "parse", "build"]  # one run's worth
    assert _record(mount, locked)["status"] == "queued"  # lock holders are never touched
    assert _record(mount, running)["status"] == "running"
    assert _record(mount, run_a)["status"] == "passed"
    assert _record(mount, run_a)["exit_code"] == 0


def test_worker_id_is_stable_within_the_process() -> None:
    assert worker.worker_id() == worker.worker_id()
    assert worker.worker_id().startswith("worker-")


def test_ci_worker_subcommand_is_registered() -> None:
    args = cli.build_parser().parse_args(["ci", "worker"])
    assert args.func is cli.cmd_ci_worker
    assert args.once is False
    assert args.poll_interval == 2.0
    assert args.mount is None
    assert args.workspace_root is None


def test_main_applies_arg_and_env_mount_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mount = tmp_path / "m"
    root = tmp_path / "ws"
    args = cli.build_parser().parse_args(
        ["ci", "worker", "--once", "--mount", str(mount), "--workspace-root", str(root)]
    )
    assert worker.main(args, probe=_fake_probe) == cli.EXIT_OK
    assert (mount / "_ci" / "worker.json").is_file()
    monkeypatch.setenv(worker.MOUNT_ENV, str(mount))
    env_args = cli.build_parser().parse_args(["ci", "worker", "--once"])
    assert worker.main(env_args, probe=_fake_probe) == cli.EXIT_OK
    assert worker.resolve_mount() == mount


def test_mount_and_workspace_root_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    assert worker.resolve_mount() == artifacts.artifacts_root()  # the store root
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://bucket/state")
    assert worker.resolve_mount() == "s3://bucket/state"  # never mangled into a Path
    monkeypatch.setenv(worker.MOUNT_ENV, "/mnt")
    assert worker.resolve_mount() == Path("/mnt")  # legacy override beats the store root
    assert worker.resolve_mount("/arg") == Path("/arg")  # arg beats env
    assert worker.resolve_workspace_root() == worker.DEFAULT_WORKSPACE_ROOT
    monkeypatch.setenv(worker.WORKSPACE_ROOT_ENV, "/ws")
    assert worker.resolve_workspace_root() == Path("/ws")


def test_heartbeat_writes_on_start_then_every_interval(tmp_path: Path) -> None:
    now = [1000.0]
    probes: list[float] = []

    def probe() -> bool:
        probes.append(now[0])
        return True

    beat = worker.Heartbeat(tmp_path, "worker-x", probe=probe, clock=lambda: now[0])
    path = tmp_path / "_ci" / "worker.json"
    assert beat.tick() is True  # announce immediately
    payload = json.loads(path.read_text())
    assert set(payload) == {"worker_id", "heartbeat_at", "warehouse_reachable", "probed_at"}
    assert payload["worker_id"] == "worker-x"
    assert payload["warehouse_reachable"] is True
    assert payload["heartbeat_at"] == datetime.fromtimestamp(1000.0, UTC).isoformat()
    now[0] = 1005.0
    assert beat.tick() is False  # inside the 10 s beat interval
    now[0] = 1010.0
    assert beat.tick() is True
    payload = json.loads(path.read_text())
    assert payload["heartbeat_at"] == datetime.fromtimestamp(1010.0, UTC).isoformat()
    assert len(probes) == 1  # 60 s probe TTL not yet reached


def test_warehouse_probe_re_runs_at_most_every_60_seconds(tmp_path: Path) -> None:
    now = [2000.0]
    results = iter([True, False])
    probes: list[float] = []

    def probe() -> bool:
        probes.append(now[0])
        return next(results)

    beat = worker.Heartbeat(tmp_path, "worker-x", probe=probe, clock=lambda: now[0])
    beat.tick()
    assert beat.warehouse_reachable is True
    for offset in (10, 20, 30, 40, 50):  # beats fire, probes do not
        now[0] = 2000.0 + offset
        beat.tick()
    assert probes == [2000.0]
    now[0] = 2060.0  # TTL elapsed: re-probe flips reachability
    beat.tick()
    assert probes == [2000.0, 2060.0]
    assert beat.warehouse_reachable is False
    payload = json.loads((tmp_path / "_ci" / "worker.json").read_text())
    assert payload["warehouse_reachable"] is False
    assert payload["probed_at"] == datetime.fromtimestamp(2060.0, UTC).isoformat()


def test_default_probe_fails_closed_without_dbt_binary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "no-such-bin"))
    assert worker.probe_warehouse() is False


# --- 3.2: parity of the dbt argv against a local run ------------------------


def _normalize(calls: list[list[str]], project_dir: Path) -> list[list[str]]:
    resolved = str(project_dir.resolve())
    return [[arg if arg != resolved else "<PROJECT>" for arg in call] for call in calls]


@pytest.mark.parametrize(
    ("command", "extra_cli", "payload", "expected_phases", "expected_select", "expect_full_refresh"),
    [
        ("run", [], {}, ["lint", "deps", "parse", "build"], "state:modified+", False),
        (
            "run",
            ["--skip-lint", "--select", "tag:slow", "--full-refresh"],
            {"select": "tag:slow", "full_refresh": True, "skip_lint": True},
            ["deps", "parse", "build"],
            "tag:slow",
            True,
        ),
        ("build", [], {}, ["build"], "state:modified+", False),
    ],
)
def test_parity_dbt_argv_worker_vs_local_run(
    monkeypatch: pytest.MonkeyPatch,
    mount: Path,
    workspace_root: Path,
    project: Path,
    state: Path,
    profiles_dir: Path,
    command: str,
    extra_cli: list[str],
    payload: dict,
    expected_phases: list[str],
    expected_select: str,
    expect_full_refresh: bool,
) -> None:
    rec = DbtRecorder()
    monkeypatch.setattr(cli, "_run_dbt", rec)
    # The local half: the same inputs, run straight through the CLI.
    baseline_argv = ["ci", command, "--pr", "7", "--project", str(project), "--execution", "local", *extra_cli]
    assert cli.main(baseline_argv) == cli.EXIT_OK
    baseline = _normalize(rec.calls, project)
    rec.calls.clear()
    rec.schemas.clear()

    # The worker half: staged create, unpacked, executed in-process.
    _stage(mount, project, command=command, **payload)
    assert worker.run(mount, workspace_root, once=True, probe=_fake_probe) == cli.EXIT_OK

    assert _normalize(rec.calls, workspace_root / RUN_ID) == baseline
    assert [call[0] for call in rec.calls] == expected_phases
    build = rec.calls[-1]
    assert build[build.index("--state") + 1] == str(state)  # --state <prod>
    assert "--defer" in build
    assert build[build.index("--select") + 1] == expected_select
    assert ("--full-refresh" in build) is expect_full_refresh
    # Server-set schema on every subprocess (D4: OFFTAKE_CI_SCHEMA, set by the worker).
    assert rec.schemas == ["offtake_ci_7"] * len(rec.calls)
    assert _record(mount)["status"] == "passed"


# --- 3.3: run lifecycle ------------------------------------------------------


def test_lifecycle_running_then_terminal_snapshot_logs_and_cleanup(
    monkeypatch: pytest.MonkeyPatch, mount: Path, workspace_root: Path, project: Path, state: Path,
    profiles_dir: Path,
) -> None:
    _stage(mount, project, command="run")
    seen: list[str] = []

    def spy(args: list[str], cwd: Path) -> None:
        seen.append(_record(mount)["status"])  # the record mid-execution

    rec = DbtRecorder(results=(0, 0, 0, 1), on_call=spy)  # the build fails (exit 1)
    monkeypatch.setattr(cli, "_run_dbt", rec)

    assert worker.run(mount, workspace_root, once=True, probe=_fake_probe) == cli.EXIT_OK

    record = _record(mount)
    assert record == {
        "v": 1,
        "run_id": RUN_ID,
        "pr": 7,
        "command": "run",
        "select": None,
        "full_refresh": False,
        "skip_lint": False,
        "schema": "offtake_ci_7",
        "status": "failed",
        "exit_code": 1,
        "queued_at": QUEUED_AT,
        "started_at": record["started_at"],
        "finished_at": record["finished_at"],
    }
    assert seen
    assert set(seen) == {"running"}
    assert record["started_at"] is not None
    assert record["finished_at"] is not None

    run_dir = mount / "runs" / "ci" / RUN_ID
    assert (run_dir / "manifest.json").is_file()
    assert (run_dir / "run_results.json").is_file()
    selection = json.loads((run_dir / "selection.json").read_text())
    assert selection == {"modified": ["model.demo.a"], "modified_downstream": ["model.demo.a"]}
    assert "dbt lint" in (run_dir / "logs" / "task_id=lint" / "attempt=0.log").read_text()
    prepare_log = (run_dir / "logs" / "task_id=prepare" / "attempt=0.log").read_text()
    assert "dbt deps" in prepare_log
    assert "dbt parse" in prepare_log
    assert "dbt build" in (run_dir / "logs" / "task_id=build" / "attempt=0.log").read_text()

    assert not (run_dir / "source.tar.gz").exists()  # staged source deleted after the run
    assert not (workspace_root / RUN_ID).exists()  # fresh, disposable workspace


def test_unexpected_exception_is_status_error_exit_2(
    monkeypatch: pytest.MonkeyPatch, mount: Path, workspace_root: Path, project: Path
) -> None:
    _stage(mount, project, command="run")

    def boom(args: list[str], cwd: Path) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "_run_dbt", boom)
    assert worker.run(mount, workspace_root, once=True, probe=_fake_probe) == cli.EXIT_OK

    record = _record(mount)
    assert record["status"] == "error"
    assert record["exit_code"] == cli.EXIT_CONFIG
    assert record["started_at"] is not None
    assert record["finished_at"] is not None
    run_dir = mount / "runs" / "ci" / RUN_ID
    assert not (run_dir / "source.tar.gz").exists()
    assert not (workspace_root / RUN_ID).exists()


def test_source_with_path_traversal_entry_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mount: Path, workspace_root: Path, project: Path
) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo("../evil.txt")
        payload = b"escaped"
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    _stage(mount, project, command="run")
    (mount / "runs" / "ci" / RUN_ID / "source.tar.gz").write_bytes(buffer.getvalue())
    rec = DbtRecorder()
    monkeypatch.setattr(cli, "_run_dbt", rec)

    assert worker.run(mount, workspace_root, once=True, probe=_fake_probe) == cli.EXIT_OK

    assert rec.calls == []  # nothing executed from a hostile archive
    record = _record(mount)
    assert record["status"] == "error"
    assert record["exit_code"] == cli.EXIT_CONFIG
    assert not (tmp_path / "evil.txt").exists()  # never escaped the workspace
    assert not (workspace_root / RUN_ID).exists()
