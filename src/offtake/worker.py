"""Delegated CI execution: the runner's pull loop (add-ci-runner-topology D1/D2).

``offtake ci worker`` is the default command of the compose ``runner``
service. It polls the store root (``$OFFTAKE_ARTIFACTS_ROOT``, a
filesystem path or an ``s3://`` prefix) for queued CI runs, claims each
one atomically, executes it through the existing ``offtake ci run|build``
path in a fresh workspace, and writes status and snapshot files back —
no worker-to-API HTTP, no new auth surface, no shared volume: ui-api
stages and the worker drains through the same store keys
(:mod:`offtake.worker_store`).

Status flows through ``<root>/runs/ci/<run_id>/run.json``:
``queued → running → passed|failed|error`` with exit code 0/1/2,
mirroring the CLI's own exit contract. Liveness is
``<root>/_ci/worker.json``, refreshed every ~10 s with
``warehouse_reachable`` from a bounded ``dbt debug`` probe re-run at most
every 60 s.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from offtake import artifacts, cli, worker_store
from offtake.snapshot import snapshot_run
from offtake.webapi import CI_HEARTBEAT_INTERVAL_S

# Legacy overrides for tests and non-stack deployments: an explicit
# ``--mount`` or ``$OFFTAKE_CI_MOUNT`` wins; otherwise the staging root is
# the store root (design D1 of the durable-state change).
MOUNT_ENV = "OFFTAKE_CI_MOUNT"
WORKSPACE_ROOT_ENV = "OFFTAKE_CI_WORKSPACE_ROOT"
DEFAULT_WORKSPACE_ROOT = Path("/tmp/offtake-ci-workspaces")

PROBE_TTL_S = 60.0  # re-probe the warehouse at most once per minute (D1)
PROBE_TIMEOUT_S = 5.0  # the probe is bounded: dbt debug never hangs the beat
DEFAULT_POLL_INTERVAL_S = 2.0

# The run record's terminal states, keyed by the CLI's own exit codes.
STATUS_BY_EXIT = {
    cli.EXIT_OK: "passed",
    cli.EXIT_DBT_FAIL: "failed",
    cli.EXIT_CONFIG: "error",
}

ProcessProbe = Callable[[], bool]
Clock = Callable[[], float]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def probe_warehouse(timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Bounded ``dbt debug`` against the stack-held profiles (D1).

    Uses the stack's own configuration (``OFFTAKE_PROFILES_DIR`` /
    ``OFFTAKE_PROJECT_DIR`` when set, else the working directory); a
    missing binary, a failure, or a timeout all read as unreachable.
    """
    args = ["dbt", "debug"]
    profiles_dir = os.environ.get(cli.PROFILES_DIR_ENV)
    if profiles_dir:
        args += ["--profiles-dir", profiles_dir]
    project_dir = os.environ.get(cli.PROJECT_DIR_ENV)
    if project_dir:
        args += ["--project-dir", project_dir]
    try:
        proc = subprocess.run(args, check=False, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


class Heartbeat:
    """``<root>/_ci/worker.json`` writer: every ~10 s, probing at most every 60 s.

    Both cadences measure against one injectable clock, so tests drive
    freshness and the probe TTL without real time or a real dbt.
    """

    def __init__(
        self,
        root: Path | str,
        worker: str,
        *,
        probe: ProcessProbe,
        clock: Clock = time.time,
    ) -> None:
        self._root = root
        self._worker = worker
        self._probe = probe
        self._clock = clock
        self._last_beat: float | None = None
        self._last_probe: float | None = None
        self._probed_at: str | None = None
        self.warehouse_reachable = False

    def tick(self, *, force: bool = False) -> bool:
        """Write the heartbeat when due; returns True when the file was written."""
        now = self._clock()
        probed = False
        if self._last_probe is None or (now - self._last_probe) >= PROBE_TTL_S:
            self.warehouse_reachable = self._probe()
            self._last_probe = now
            self._probed_at = datetime.fromtimestamp(now, UTC).isoformat()
            probed = True
        beat_due = self._last_beat is None or (now - self._last_beat) >= CI_HEARTBEAT_INTERVAL_S
        if not (force or probed or beat_due):
            return False
        worker_store.write_heartbeat(
            self._root,
            {
                "worker_id": self._worker,
                "heartbeat_at": datetime.fromtimestamp(now, UTC).isoformat(),
                "warehouse_reachable": self.warehouse_reachable,
                "probed_at": self._probed_at,
            },
        )
        self._last_beat = now
        return True


_PROCESS_WORKER_ID: str | None = None


def worker_id() -> str:
    """Stable for the process lifetime (D1): every heartbeat names the same worker."""
    global _PROCESS_WORKER_ID
    if _PROCESS_WORKER_ID is None:
        _PROCESS_WORKER_ID = f"worker-{uuid.uuid4().hex[:12]}"
    return _PROCESS_WORKER_ID


def resolve_mount(value: str | Path | None = None) -> Path | str:
    """Staging root: explicit ``--mount`` → ``$OFFTAKE_CI_MOUNT`` → store root."""
    if value:
        return _root_value(value)
    env = os.environ.get(MOUNT_ENV)
    if env:
        return _root_value(env)
    return artifacts.artifacts_root()


def _root_value(value: str | Path) -> Path | str:
    """A filesystem override stays a Path; an ``s3://`` override never gets mangled into one."""
    return value if artifacts.is_s3_uri(str(value)) else Path(value)


def resolve_workspace_root(value: str | Path | None = None) -> Path:
    if value:
        return Path(value)
    env = os.environ.get(WORKSPACE_ROOT_ENV)
    return Path(env) if env else DEFAULT_WORKSPACE_ROOT


# --- per-run execution (3.2/3.3) --------------------------------------------


def _extract_source(source: bytes, workspace: Path) -> None:
    """Unpack the staged source bytes into the fresh workspace, refusing traversal (3.2).

    Only regular files and directories with confined names are accepted —
    the CLI's own packer emits nothing else — so no symlink, hardlink, or
    dot-dot entry can land outside the workspace.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(source), mode="r:gz") as tar:
            for member in tar.getmembers():
                name = Path(member.name)
                if name.is_absolute() or ".." in name.parts:
                    raise ValueError(f"source archive contains a path-traversal entry: {member.name!r}")
                if not (member.isfile() or member.isdir()):
                    raise ValueError(f"source archive contains a non-file entry: {member.name!r}")
            tar.extractall(workspace, filter="data")
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise ValueError(f"could not unpack source archive: {exc}") from None


def _phase_of(dbt_args: list[str]) -> str:
    """The snapshot phase a dbt invocation belongs to: lint | prepare | build."""
    if dbt_args and dbt_args[0] in ("deps", "parse"):
        return "prepare"
    if dbt_args and dbt_args[0] == "lint":
        return "lint"
    return "build"


@contextmanager
def _redirected_stdio(handle: TextIO) -> Generator[None]:
    """Point the phase's output at the log, at both levels.

    Python-level ``sys.stdout``/``sys.stderr`` (the CLI's own messages)
    and process fds 1/2 (what the dbt subprocess inherits) both land in
    the phase log for the duration of the block.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    saved_fd_out, saved_fd_err = os.dup(1), os.dup(2)
    saved_out, saved_err = sys.stdout, sys.stderr
    try:
        sys.stdout = handle
        sys.stderr = handle
        os.dup2(handle.fileno(), 1)
        os.dup2(handle.fileno(), 2)
        yield
    finally:
        handle.flush()
        sys.stdout, sys.stderr = saved_out, saved_err
        os.dup2(saved_fd_out, 1)
        os.dup2(saved_fd_err, 2)
        os.close(saved_fd_out)
        os.close(saved_fd_err)


def _argv_for(record: dict[str, Any], workspace: Path) -> list[str]:
    """The existing command path with ``--execution local`` and the stack's config.

    ``--execution local`` is what makes the worker provably HTTP-free: it
    must never probe the topology it itself answers. Profiles come from
    ``OFFTAKE_PROFILES_DIR`` (passed explicitly when set, so the run is
    authenticated by the stack's configuration, never the uploaded source).
    """
    argv = ["ci", str(record["command"]), "--pr", str(record["pr"]), "--project", str(workspace)]
    profiles_dir = os.environ.get(cli.PROFILES_DIR_ENV)
    if profiles_dir:
        argv += ["--profiles-dir", profiles_dir]
    argv.append("--execution")
    argv.append("local")
    if record.get("select"):
        argv += ["--select", str(record["select"])]
    if record.get("full_refresh"):
        argv.append("--full-refresh")
    if record.get("command") == "run" and record.get("skip_lint"):
        argv.append("--skip-lint")
    return argv


def _invoke(record: dict[str, Any], workspace: Path, *, logs_root: Path, run_id: str) -> int:
    """Run ``offtake ci run|build`` in-process, capturing each phase's output.

    The current ``cli._run_dbt`` is wrapped for the duration so every dbt
    invocation's stdout/stderr lands under the snapshot's
    ``logs/task_id=<phase>/attempt=0.log`` layout (3.3), then restored.
    """
    original = cli._run_dbt

    def phase_dbt(args: list[str], cwd: Path) -> int | None:
        log_path = logs_root / "ci" / run_id / f"task_id={_phase_of(args)}" / "attempt=0.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", buffering=1) as handle, _redirected_stdio(handle):
            return original(args, cwd)

    cli._run_dbt = phase_dbt
    try:
        return cli.main(_argv_for(record, workspace))
    finally:
        cli._run_dbt = original


def _execute_claimed(
    root: Path | str,
    run_id: str,
    record: dict[str, Any],
    *,
    workspace_root: Path,
) -> tuple[str, int]:
    """Unpack, execute, snapshot, clean up → (status, exit_code).

    The workspace and the staged source are deleted on every path (the
    source only after the snapshot has copied what it needs), so no
    compiled or cached output survives into a later run.
    """
    workspace = workspace_root / run_id
    logs_root = Path(tempfile.mkdtemp(prefix=f"offtake-ci-logs-{run_id}-"))
    try:
        shutil.rmtree(workspace, ignore_errors=True)  # fresh workspace, every run
        workspace.mkdir(parents=True)
        source = worker_store.read_source(root, run_id)
        if source is None:
            raise ValueError("staged source archive is missing")
        _extract_source(source, workspace)
        pr = int(record["pr"])
        os.environ[cli.CI_SCHEMA_ENV] = str(record.get("schema") or cli.ci_schema_name(pr))
        exit_code = _invoke(record, workspace, logs_root=logs_root, run_id=run_id)
        snapshot_run(
            project_dir=workspace,
            dag_id="ci",
            run_id=run_id,
            root=root,
            logs_root=logs_root,
        )
        status = STATUS_BY_EXIT.get(exit_code)
        return (status, exit_code) if status is not None else ("error", cli.EXIT_CONFIG)
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(logs_root, ignore_errors=True)
        worker_store.delete_source(root, run_id)


def _handle_claimed(
    root: Path | str, run_id: str, record: dict[str, Any], *, workspace_root: Path
) -> None:
    """running (started_at) → terminal (finished_at, exit_code), atomically."""
    record = {**record, "status": "running", "started_at": _now_iso()}
    worker_store.write_record(root, run_id, record)
    try:
        status, exit_code = _execute_claimed(root, run_id, record, workspace_root=workspace_root)
    except Exception as exc:  # noqa: BLE001 — any unexpected exception is status=error, exit 2 (3.3)
        print(f"offtake: ci worker: run {run_id} errored: {exc}", file=sys.stderr)
        status, exit_code = "error", cli.EXIT_CONFIG
    worker_store.write_record(
        root, run_id, {**record, "status": status, "exit_code": exit_code, "finished_at": _now_iso()}
    )


def _drain(root: Path | str, workspace_root: Path) -> int:
    """Claim and execute every currently queued run; returns how many ran."""
    processed = 0
    for run_id in worker_store.queued_run_ids(root):
        record = worker_store.read_record(root, run_id)
        if record is None or record.get("status") != "queued":
            continue
        if not worker_store.claim(root, run_id, worker_id()):  # the loser skips the run
            continue
        _handle_claimed(root, run_id, record, workspace_root=workspace_root)
        processed += 1
    return processed


# --- the loop (3.1) ----------------------------------------------------------


def _tick_forever(heartbeat: Heartbeat, stop: threading.Event) -> None:
    """Keep the heartbeat fresh during long runs — the main loop may be blocked."""
    while not stop.wait(CI_HEARTBEAT_INTERVAL_S):
        try:
            heartbeat.tick()
        except (OSError, artifacts.ArtifactStoreError) as exc:
            print(f"offtake: ci worker: heartbeat write failed: {exc}", file=sys.stderr)


def run(
    root: Path | str,
    workspace_root: Path,
    *,
    once: bool = False,
    poll_interval: float = DEFAULT_POLL_INTERVAL_S,
    probe: ProcessProbe | None = None,
    clock: Clock = time.time,
) -> int:
    """Poll ``<root>/runs/ci/`` for queued runs until stopped (or drained with ``once``)."""
    heartbeat = Heartbeat(root, worker_id(), probe=probe or probe_warehouse, clock=clock)
    heartbeat.tick()  # announce immediately: liveness before the first poll
    stop = threading.Event()
    ticker: threading.Thread | None = None
    if not once:
        ticker = threading.Thread(target=_tick_forever, args=(heartbeat, stop), daemon=True, name="ci-heartbeat")
        ticker.start()
    try:
        while True:
            _drain(root, workspace_root)
            if once:
                return cli.EXIT_OK
            stop.wait(poll_interval)
    finally:
        stop.set()
        if ticker is not None:
            ticker.join(timeout=PROBE_TIMEOUT_S + 1.0)


def main(
    args: argparse.Namespace,
    *,
    probe: ProcessProbe | None = None,
    clock: Clock = time.time,
) -> int:
    """``offtake ci worker`` entrypoint: resolve overrides, then poll."""
    return run(
        resolve_mount(args.mount),
        resolve_workspace_root(args.workspace_root),
        once=args.once,
        poll_interval=args.poll_interval,
        probe=probe,
        clock=clock,
    )
