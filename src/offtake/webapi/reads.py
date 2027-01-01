"""Store-backed read paths: results, logs, artifacts, lineage, freshness, catalog."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from .. import artifacts, lineage
from ..cli import _project_identity
from ..orchestrators.airflow import JOB_RETRIES_DEFAULT, JOB_RETRIES_ENV
from ..snapshot import find_freshness_snapshot, find_run_snapshot
from .payloads import PROJECT_DIR_ENV, ApiError, ArtifactPayload, Json

log = logging.getLogger(__name__)

# Snapshot artifact names the run-detail links may request (D3 allowlist).
ALLOWED_ARTIFACTS = frozenset({"manifest.json", "run_results.json", "selection.json"})


def _read_results(snapshot: Path | str) -> list[Json] | None:
    """Node results from the snapshot's run_results.json, or None.

    Missing or malformed content logs a warning and degrades to None — the
    UI renders its empty state, the endpoint never 500s (task 2.4). Store
    connectivity failures raise instead (design D2 → store_unavailable).
    """
    location = artifacts.join_location(snapshot, "run_results.json")
    try:
        text = artifacts.read_text(location)
        if text is None:
            return None
        raw = json.loads(text)
    except (OSError, ValueError) as exc:
        log.warning("run results unreadable at %s: %s", location, exc)
        return None
    results = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(results, list) or not all(isinstance(entry, dict) for entry in results):
        log.warning("unexpected run results shape at %s", location)
        return None
    return results


def _read_step_logs(snapshot: Path | str) -> dict[str, str] | None:
    """Latest attempt log per step of the snapshot, or None when absent."""
    if artifacts.is_s3_uri(str(snapshot)):
        return _read_step_logs_s3(str(snapshot))
    logs_dir = Path(snapshot) / "logs"
    if not logs_dir.is_dir():
        return None
    steps: dict[str, str] = {}
    for task_dir in sorted(logs_dir.iterdir()):
        if not task_dir.is_dir():
            continue
        attempts = list(task_dir.glob("attempt=*.log"))
        if not attempts:
            continue
        latest = max(attempts, key=lambda p: p.stat().st_mtime)
        try:
            # Airflow's log layout prefixes task dirs with "task_id=" — the
            # viewer labels steps by task name.
            steps[task_dir.name.removeprefix("task_id=")] = latest.read_text(errors="replace")
        except OSError as exc:
            log.warning("step log unreadable at %s: %s", latest, exc)
    return steps or None


def _read_step_logs_s3(snapshot: str) -> dict[str, str] | None:
    """Latest attempt per step from ``<snapshot>/logs/`` objects (design D3).

    The listing picks each step's newest attempt by ``LastModified``; only
    those objects are fetched — per-file GetObject at MVP scale.
    """
    bucket, prefix = artifacts.s3_split(snapshot)
    logs_prefix = f"{prefix.rstrip('/')}/logs/"
    contents, _ = artifacts.list_objects(f"s3://{bucket}/{logs_prefix}")
    latest: dict[str, tuple[datetime, str]] = {}
    for obj in contents:
        key = str(obj.get("Key", ""))
        mtime = obj.get("LastModified")
        if not key.startswith(logs_prefix) or mtime is None:
            continue
        task, sep, fname = key[len(logs_prefix) :].partition("/")
        if not sep or "/" in fname or not fname.startswith("attempt=") or not fname.endswith(".log"):
            continue
        label = task.removeprefix("task_id=")
        if label not in latest or mtime > latest[label][0]:
            latest[label] = (mtime, key)
    steps: dict[str, str] = {}
    for label, (_mtime, key) in latest.items():
        text = artifacts.get_object_text(f"s3://{bucket}/{key}")
        if text is not None:
            steps[label] = text
    return steps or None


def _run_results(run_id: str, store_root: str) -> tuple[int, Json]:
    snapshot = find_run_snapshot(run_id, store_root)
    if snapshot is None:
        return 200, {"run_id": run_id, "results": None, "logs": None}
    return 200, {
        "run_id": run_id,
        "results": _read_results(snapshot),
        "logs": _read_step_logs(snapshot),
    }


def _run_artifact(run_id: str, name: str, store_root: str) -> tuple[int, Json]:
    if name not in ALLOWED_ARTIFACTS:
        raise ApiError(404, "not_found", f"unknown artifact: {name!r}")
    snapshot = find_run_snapshot(run_id, store_root)
    if snapshot is None:
        raise ApiError(404, "not_found", f"no snapshot for run: {run_id!r}")
    location = artifacts.join_location(snapshot, name)
    try:
        text = artifacts.read_text(location)
    except OSError as exc:
        log.warning("artifact unreadable at %s: %s", location, exc)
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}") from None
    if text is None:
        raise ApiError(404, "not_found", f"artifact not found: {name!r}")
    try:
        content = json.loads(text)
    except ValueError as exc:
        log.warning("artifact unreadable at %s: %s", location, exc)
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}") from None
    if not isinstance(content, dict):
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}")
    return 200, ArtifactPayload(content, name)


def _lineage_graph(store_root: str) -> tuple[int, Json]:
    """``GET /api/lineage`` — stripped graph, newest snapshot manifest first (D2)."""
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    manifest = lineage.find_manifest(store_root, project)
    if manifest is None:
        raise ApiError(404, "not_found", "no lineage manifest available")
    payload = lineage.graph_payload(manifest)
    if payload is None:
        raise ApiError(404, "not_found", "lineage manifest unreadable")
    return 200, payload


def _blast_radius(run_id: str, store_root: str) -> tuple[int, Json]:
    """``GET /api/runs/{run_id}/blast-radius`` — the run's persisted selection (D2)."""
    snapshot = find_run_snapshot(run_id, store_root)
    if snapshot is None:
        raise ApiError(404, "not_found", f"no snapshot for run: {run_id!r}")
    payload = lineage.blast_radius(snapshot)
    if payload is None:
        raise ApiError(404, "not_found", f"no blast radius for run: {run_id!r}")
    return 200, payload


def _freshness(store_root: str) -> tuple[int, Json]:
    """Latest freshness snapshot + when it was produced (design D3/D4)."""
    found = find_freshness_snapshot(store_root)
    empty: Json = {"produced_at": None, "results": None}
    if found is None:
        return 200, empty
    location, produced_at = found
    try:
        text = artifacts.read_text(location)
        if text is None:
            return 200, empty
        raw = json.loads(text)
        results = raw.get("results") if isinstance(raw, dict) else raw
    except (OSError, ValueError) as exc:
        log.warning("freshness results unreadable at %s: %s", location, exc)
        return 200, empty
    if not isinstance(results, list):
        log.warning("unexpected freshness results shape at %s", location)
        return 200, empty
    return 200, {"produced_at": produced_at.isoformat(), "results": results}


def _find_catalog(root: str, project: str) -> Path | str | None:
    """Locate the catalog to serve (design D3, single store root per D2).

    The project's ``prod`` environment wins whenever its catalog exists;
    otherwise the newest ``<project>/<env>/catalog.json`` — by mtime on a
    filesystem root, by ``LastModified`` over one listing on ``s3://``.
    One root only: the injected/test root or ``$OFFTAKE_ARTIFACTS_ROOT``,
    never a dual mount+store scan.
    """
    if artifacts.is_s3_uri(root):
        bucket, prefix = artifacts.s3_split(root)
        # Empty-prefix guard, same as every other key join (artifacts,
        # lineage, snapshot): a bare ``s3://bucket`` root — the shape both
        # compose and the chart document — otherwise lists ``/project/`` and
        # matches nothing (keys carry no leading slash).
        base_prefix = f"{prefix.rstrip('/')}/{project}/" if prefix else f"{project}/"
        contents, _ = artifacts.list_objects(f"s3://{bucket}/{base_prefix}")
        # Depth parity with the filesystem glob ``<root>/<project>/<env>/catalog.json``.
        candidates = [
            obj
            for obj in contents
            if str(obj.get("Key", "")).endswith("/catalog.json")
            and obj.get("LastModified")
            and str(obj["Key"])[len(base_prefix) :].count("/") == 1
        ]
        if not candidates:
            return None
        bucket, _ = artifacts.s3_split(root)
        prod = [obj for obj in candidates if str(obj["Key"]).endswith("/prod/catalog.json")]
        chosen = prod[0] if prod else max(candidates, key=lambda obj: obj["LastModified"])
        return f"s3://{bucket}/{chosen['Key']}"
    base_dir = Path(root)
    prod = base_dir / project / "prod" / "catalog.json"
    if prod.is_file():
        return prod
    candidates = [path for path in base_dir.glob("*/*/catalog.json") if path.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _catalog(store_root: str) -> tuple[int, Json]:
    """``GET /api/catalog`` — the persisted catalog, served as-is (design D3/D4).

    An absent or unparseable catalog degrades to the standard 404 envelope
    — never a 500; store connectivity maps to store_unavailable (D2).
    """
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    location = _find_catalog(store_root, project)
    if location is None:
        raise ApiError(404, "not_found", "no catalog available")
    try:
        text = artifacts.read_text(location)
    except OSError as exc:
        log.warning("catalog unreadable at %s: %s", location, exc)
        raise ApiError(404, "not_found", "catalog unreadable") from None
    if text is None:
        raise ApiError(404, "not_found", "no catalog available")
    try:
        payload = json.loads(text)
    except ValueError as exc:
        log.warning("catalog unreadable at %s: %s", location, exc)
        raise ApiError(404, "not_found", "catalog unreadable") from None
    if not isinstance(payload, dict):
        raise ApiError(404, "not_found", "catalog unreadable")
    return 200, payload


def _environments() -> tuple[int, Json]:
    """``GET /api/environments`` — inventory + prod bootstrap + context.

    Inventory from the artifact store (design D1); the prod status is
    derived from it, never stored (D2); context fields are what this
    service actually knows (D3).
    """
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    root = artifacts.artifacts_root()
    environments = [
        {
            "key": key,
            "has_manifest": has_manifest,
            "has_catalog": has_catalog,
            "last_written": last_written.isoformat() if last_written else None,
        }
        for key, has_manifest, has_catalog, last_written in artifacts.list_environments(root, project)
    ]
    prod = next((env for env in environments if env["key"] == "prod"), {})
    seeded = bool(prod.get("has_manifest"))
    return 200, {
        "environments": environments,
        "prod": {"seeded": seeded, "last_written": prod.get("last_written") if seeded else None},
        "context": {
            "artifacts_root": root,
            "s3": artifacts.is_s3_uri(root),
            "dev_environment": artifacts.dev_environment(),
            "job_retries": int(os.environ.get(JOB_RETRIES_ENV, str(JOB_RETRIES_DEFAULT))),
        },
    }
