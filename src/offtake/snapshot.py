"""Per-run artifact snapshots (add-control-plane-ui, design D4).

``target/`` in the mounted project is last-writer-wins across concurrent
runs, so every run copies its own results at finalization: the render layer
appends a snapshot task (``trigger_rule: all_done``) that lands the run's
``run_results.json``, ``manifest.json``, optional ``freshness.json``,
optional ``selection.json`` (state-based builds, add-lineage-blast-radius),
and the Airflow step logs under ``<root>/runs/<dag_id>/<run_id>/``.

The destination is ``<root>/runs/<dag_id>/<run_id>/`` where ``root``
resolves ``$OFFTAKE_ARTIFACTS_ROOT`` (add-object-store-snapshots, design
D1): an ``s3://`` prefix uploads each file through the artifact-store
helpers and the snapshot lands beside the D7 keys, so run retention
scoped to ``runs/`` can never expire a state baseline. A filesystem root
(bind-mount mode) writes the local tree as before.
"""

from __future__ import annotations

import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from . import artifacts

_LOG = logging.getLogger(__name__)

ARTIFACTS_MOUNT = Path("/workspace/artifacts")
LOGS_ROOT_ENV = "AIRFLOW__LOGGING__BASE_LOG_FOLDER"
DEFAULT_LOGS_ROOT = Path("/opt/airflow/logs")

RESULT_FILES = ("run_results.json", "manifest.json")
FRESHNESS_FILE = "freshness.json"
# State-based selection overlay (add-lineage-blast-radius, D6): copied when
# present — a full build simply has no selection file to snapshot.
SELECTION_FILE = "selection.json"


def _valid_run_id(run_id: str) -> bool:
    """A single safe path segment — enforced before *any* store call (D2)."""
    return bool(run_id) and run_id not in (".", "..") and not any(c in run_id for c in "/\\\x00")


def find_run_snapshot(run_id: str, root: Path | str = ARTIFACTS_MOUNT) -> Path | str | None:
    """Locate ``<root>/runs/<dag_id>/<run_id>`` for any dag id.

    The run id arrives from the URL, so it must stay a single path segment:
    separators (including encoded ``%2F``) and dot-segments are rejected
    before any store call rather than allowed to escape the root.
    ``s3://`` roots answer with the run's key prefix as a URI; filesystem
    roots answer with the snapshot directory (design D2).
    """
    if not _valid_run_id(run_id):
        return None
    root_str = str(root)
    if artifacts.is_s3_uri(root_str):
        return _s3_find_run_snapshot(root_str, run_id)
    runs_root = Path(root) / "runs"
    if not runs_root.is_dir():
        return None
    for dag_dir in runs_root.iterdir():
        candidate = dag_dir / run_id
        if candidate.is_dir():
            return candidate
    return None


def _s3_find_run_snapshot(root: str, run_id: str) -> str | None:
    """The run's key prefix under ``<root>/runs/`` from one listing (D2)."""
    bucket, prefix = artifacts.s3_split(root)
    runs_prefix = f"{prefix.rstrip('/')}/runs/" if prefix else "runs/"
    contents, _ = artifacts.list_objects(f"s3://{bucket}/{runs_prefix}")
    for obj in contents:
        key = str(obj.get("Key", ""))
        if not key.startswith(runs_prefix):
            continue
        parts = key[len(runs_prefix) :].split("/")
        if len(parts) >= 3 and parts[1] == run_id:
            return f"s3://{bucket}/{runs_prefix}{parts[0]}/{run_id}"
    return None


def find_freshness_snapshot(
    root: Path | str = ARTIFACTS_MOUNT,
) -> tuple[Path | str, datetime] | None:
    """Newest ``freshness.json`` under ``<root>/runs/``: ``(location, produced_at)``.

    Filesystem roots compare mtimes; ``s3://`` roots compare ``LastModified``
    from the listing — one paginated listing, no per-run gets (design D2/D3).
    """
    root_str = str(root)
    if artifacts.is_s3_uri(root_str):
        bucket, prefix = artifacts.s3_split(root_str)
        runs_prefix = f"{prefix.rstrip('/')}/runs/" if prefix else "runs/"
        contents, _ = artifacts.list_objects(f"s3://{bucket}/{runs_prefix}")
        candidates = [
            obj
            for obj in contents
            if str(obj.get("Key", "")).endswith(f"/{FRESHNESS_FILE}") and obj.get("LastModified")
        ]
        if not candidates:
            return None
        newest = max(candidates, key=lambda obj: obj["LastModified"])
        return f"s3://{bucket}/{newest['Key']}", newest["LastModified"]
    runs_root = Path(root) / "runs"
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
    latest = max(candidates, key=lambda d: (d / FRESHNESS_FILE).stat().st_mtime)
    freshness = latest / FRESHNESS_FILE
    return freshness, datetime.fromtimestamp(freshness.stat().st_mtime, tz=UTC)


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
    root: str | Path | None = None,
    logs_root: Path | None = None,
) -> Path | str:
    """Land this run's snapshot under ``<root>/runs/<dag_id>/<run_id>/`` (D1).

    ``root`` defaults to ``$OFFTAKE_ARTIFACTS_ROOT``. Missing inputs are
    logged and skipped, never raised: a failed run may have no
    ``run_results.json``, a pre-manifest run has no ``manifest.json``, and
    log flushing can lag the final task. Returns the destination directory
    for a filesystem root, the ``s3://`` URI for an ``s3://`` root.
    """
    target = Path(project_dir) / "target"
    names = [*RESULT_FILES, SELECTION_FILE]
    if freshness:
        names.append(FRESHNESS_FILE)
    files: list[tuple[Path, str]] = []
    for name in names:
        source = target / name
        if source.is_file():
            files.append((source, name))
        else:
            _LOG.info("snapshot %s/%s: %s absent, skipping", dag_id, run_id, source)

    if logs_root is None:
        logs_root = Path(os.environ.get(LOGS_ROOT_ENV, str(DEFAULT_LOGS_ROOT)))
    run_logs = find_run_logs(logs_root, dag_id, run_id)
    if run_logs is not None:
        files.extend(
            (path, f"logs/{path.relative_to(run_logs).as_posix()}")
            for path in sorted(run_logs.rglob("*"))
            if path.is_file()
        )
    else:
        _LOG.info("snapshot %s/%s: no step logs under %s", dag_id, run_id, logs_root)

    resolved = str(artifacts.artifacts_root() if root is None else root)
    if artifacts.is_s3_uri(resolved):
        return _upload_snapshot(resolved, dag_id, run_id, files)
    dest = Path(resolved) / "runs" / dag_id / run_id
    dest.mkdir(parents=True, exist_ok=True)
    for source, rel in files:
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest / rel)
    return dest


def _upload_snapshot(root: str, dag_id: str, run_id: str, files: list[tuple[Path, str]]) -> str:
    """Upload each collected file under ``<root>/runs/<dag_id>/<run_id>/``.

    Connectivity and credential failures surface as
    :class:`artifacts.ArtifactStoreError` — a snapshot that silently
    vanishes is worse than a failed finalization task.
    """
    from boto3.exceptions import S3UploadFailedError
    from botocore.exceptions import BotoCoreError, ClientError

    destination = f"{root.rstrip('/')}/runs/{dag_id}/{run_id}"
    bucket, prefix = artifacts.s3_split(destination)
    client = artifacts._s3_client()
    for source, rel in files:
        key = f"{prefix}/{rel}" if prefix else rel
        try:
            client.upload_file(str(source), bucket, key)
        except (ClientError, BotoCoreError, S3UploadFailedError) as exc:
            raise artifacts.ArtifactStoreError(f"cannot write s3://{bucket}/{key}: {exc}") from exc
    return destination
