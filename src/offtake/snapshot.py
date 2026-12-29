"""Per-run artifact snapshots (add-control-plane-ui, design D4).

``target/`` in the mounted project is last-writer-wins across concurrent
runs, so every run copies its own results at finalization: the render layer
appends a snapshot task (``trigger_rule: all_done``) that lands the run's
``run_results.json``, ``manifest.json``, optional ``freshness.json``,
optional ``selection.json`` (state-based builds, add-lineage-blast-radius),
and the Airflow step logs under ``<mount>/runs/<dag_id>/<run_id>/``.

The destination is the local artifacts bind mount
(``/workspace/artifacts``) — independent of ``$OFFTAKE_ARTIFACTS_ROOT``,
which the airflow service points at the S3 store (design D4).
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

_LOG = logging.getLogger(__name__)

ARTIFACTS_MOUNT = Path("/workspace/artifacts")
LOGS_ROOT_ENV = "AIRFLOW__LOGGING__BASE_LOG_FOLDER"
DEFAULT_LOGS_ROOT = Path("/opt/airflow/logs")

RESULT_FILES = ("run_results.json", "manifest.json")
FRESHNESS_FILE = "freshness.json"
# State-based selection overlay (add-lineage-blast-radius, D6): copied when
# present — a full build simply has no selection file to snapshot.
SELECTION_FILE = "selection.json"


def find_run_snapshot(run_id: str, mount: Path = ARTIFACTS_MOUNT) -> Path | None:
    """Locate ``<mount>/runs/<dag_id>/<run_id>`` for any dag id.

    The run id arrives from the URL, so it must stay a single path segment:
    separators (including encoded ``%2F``) and dot-segments are rejected
    rather than allowed to escape the mount.
    """
    if not run_id or run_id in (".", "..") or any(c in run_id for c in "/\\\x00"):
        return None
    runs_root = mount / "runs"
    if not runs_root.is_dir():
        return None
    for dag_dir in runs_root.iterdir():
        candidate = dag_dir / run_id
        if candidate.is_dir():
            return candidate
    return None


def find_freshness_snapshot(mount: Path = ARTIFACTS_MOUNT) -> Path | None:
    """Newest snapshot directory holding a ``freshness.json`` (design D3)."""
    runs_root = mount / "runs"
    if not runs_root.is_dir():
        return None
    candidates = [
        run_dir
        for dag_dir in runs_root.iterdir()
        if dag_dir.is_dir()
        for run_dir in dag_dir.iterdir()
        if run_dir.is_dir() and (run_dir / FRESHNESS_FILE).is_file()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda d: (d / FRESHNESS_FILE).stat().st_mtime)


def find_run_logs(logs_root: Path, dag_id: str, run_id: str) -> Path | None:
    """Locate ``<logs_root>/<dag>/<run>``, tolerating both Airflow log
    layouts (``dag_id=``/``run_id=``-prefixed directories and plain names).
    """
    if not logs_root.is_dir():
        return None
    for dag_dir in sorted(logs_root.iterdir()):
        if dag_dir.name not in (dag_id, f"dag_id={dag_id}") or not dag_dir.is_dir():
            continue
        for run_dir in dag_dir.iterdir():
            if run_dir.name in (run_id, f"run_id={run_id}") and run_dir.is_dir():
                return run_dir
    return None


def snapshot_run(
    project_dir: str | Path,
    *,
    dag_id: str,
    run_id: str,
    freshness: bool = False,
    mount: Path = ARTIFACTS_MOUNT,
    logs_root: Path | None = None,
) -> Path:
    """Copy this run's artifacts into ``<mount>/runs/<dag_id>/<run_id>/``.

    Missing inputs are logged and skipped, never raised: a failed run may
    have no ``run_results.json``, a pre-manifest run has no
    ``manifest.json``, and log flushing can lag the final task. Returns the
    destination directory.
    """
    dest = mount / "runs" / dag_id / run_id
    dest.mkdir(parents=True, exist_ok=True)

    target = Path(project_dir) / "target"
    names = [*RESULT_FILES, SELECTION_FILE]
    if freshness:
        names.append(FRESHNESS_FILE)
    for name in names:
        source = target / name
        if source.is_file():
            shutil.copy2(source, dest / name)
        else:
            _LOG.info("snapshot %s/%s: %s absent, skipping", dag_id, run_id, source)

    if logs_root is None:
        logs_root = Path(os.environ.get(LOGS_ROOT_ENV, str(DEFAULT_LOGS_ROOT)))
    run_logs = find_run_logs(logs_root, dag_id, run_id)
    if run_logs is not None:
        shutil.copytree(run_logs, dest / "logs", dirs_exist_ok=True)
    else:
        _LOG.info("snapshot %s/%s: no step logs under %s", dag_id, run_id, logs_root)
    return dest
