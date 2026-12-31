"""Lineage: state-selection recording + graph reads (add-lineage-blast-radius).

Design D1: ``selection.json`` is dbt's own ``state:modified``/``state:modified+``
answer, recorded at build time — the read path never shells out and never
reimplements state comparison (and its documented caveats). Design D2: graph
discovery, stripping, and closure logic live here so ``webapi.py`` stays
routing-only.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections import deque
from pathlib import Path
from typing import Any

from . import artifacts
from .snapshot import SELECTION_FILE

log = logging.getLogger(__name__)

MANIFEST_FILE = "manifest.json"

# Node fields the Lineage screen renders — a stripped payload, never the raw
# multi-MB manifest (design D2).
NODE_FIELDS = ("id", "resource_type", "name", "path", "materialization", "description")

Json = dict[str, Any]

# mtime-keyed manifest parse cache: one manifest parsed once per request
# storm (design D2), bounded so a long-lived server cannot accumulate dead
# entries as run snapshots pile up.
_PARSE_CACHE: dict[Path, tuple[int, Json]] = {}
_PARSE_CACHE_LIMIT = 64


# --- selection recording (design D1) ---------------------------------------


def _parse_ls_output(stdout: str) -> list[str]:
    """Unique ids from ``dbt ls --output json --output-keys unique_id`` stdout.

    dbt 2.x interleaves its banner, a ``Selected nodes`` header, and the
    execution summary on the same stream, so every line that is not a JSON
    entry is ignored — only a non-zero exit reports failure. No JSON entries
    is a legitimately empty selection (nothing modified).
    """
    ids: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("unique_id"), str):
            ids.append(entry["unique_id"])
    return list(dict.fromkeys(ids))  # dedupe, keep dbt's order


def _dbt_ls(
    select: str,
    project: Path,
    profiles: Path,
    state_dir: Path,
    target: str | None,
) -> list[str] | None:
    """Run one ``dbt ls`` state selection; unique ids, or None on any failure."""
    args = [
        "dbt",
        "ls",
        "--project-dir",
        str(project),
        "--profiles-dir",
        str(profiles),
        "--state",
        str(state_dir),
        "--select",
        select,
        "--output",
        "json",
        "--output-keys",
        "unique_id",
    ]
    if target:
        args += ["--target", target]
    try:
        proc = subprocess.run(args, cwd=project, check=False, capture_output=True, text=True)
    except OSError as exc:  # missing dbt binary (or unreadable project dir)
        log.warning("selection not recorded: %s", exc)
        return None
    if proc.returncode != 0:
        log.warning(
            "dbt ls %s failed (exit %s): %s",
            select,
            proc.returncode,
            (proc.stderr or "").strip(),
        )
        return None
    return _parse_ls_output(proc.stdout)


def record_selection(
    project: Path,
    state_dir: Path,
    *,
    profiles_dir: Path | None = None,
    target: str | None = None,
) -> bool:
    """Write ``target/selection.json`` from dbt's own state diff (design D1).

    Best-effort and total: a missing state manifest, a failing ``dbt ls``, or
    a missing dbt binary logs a warning and writes nothing — never raises.
    Returns True only when the file was written.

    Any pre-existing ``selection.json`` is cleared first: a failed recording
    must leave no file behind, or the run snapshot would pick up a stale
    selection from an earlier run (``target/`` is last-writer-wins).
    """
    project = Path(project)
    state_dir = Path(state_dir)
    selection = project / "target" / SELECTION_FILE
    selection.unlink(missing_ok=True)

    if not (state_dir / MANIFEST_FILE).is_file():
        log.warning("selection not recorded: no state manifest at %s", state_dir)
        return False

    profiles = Path(profiles_dir) if profiles_dir else project
    modified = _dbt_ls("state:modified", project, profiles, state_dir, target)
    if modified is None:
        return False
    modified_downstream = _dbt_ls("state:modified+", project, profiles, state_dir, target)
    if modified_downstream is None:
        return False

    selection.parent.mkdir(parents=True, exist_ok=True)
    selection.write_text(
        json.dumps(
            {"modified": modified, "modified_downstream": modified_downstream}, indent=2
        )
        + "\n"
    )
    return True


# --- manifest discovery + stripping (design D2) -----------------------------


def find_manifest(root: Path | str, project: str, *, env: str = "prod") -> Path | str | None:
    """Newest run-snapshot manifest, else the store's env manifest.

    Order per design D2: run snapshots first (the graph as of the latest
    run), then the store's env manifest. ``s3://`` roots list ``runs/`` by
    ``LastModified`` and fall back to the root's own ``<project>/<env>/``
    manifest — one root, resolved by the caller (add-object-store-snapshots
    D2).
    """
    root_str = str(root)
    if artifacts.is_s3_uri(root_str):
        return _s3_find_manifest(root_str, project, env=env)
    runs_root = Path(root) / "runs"
    if runs_root.is_dir():
        candidates = [path for path in runs_root.glob("*/*/manifest.json") if path.is_file()]
        if candidates:
            return max(candidates, key=lambda path: path.stat().st_mtime)
    # Stored fallback: the configured store root (env), exactly as before —
    # which may itself be an ``s3://`` root now that reads go over the store.
    store_root = artifacts.artifacts_root()
    if artifacts.is_s3_uri(store_root):
        return _s3_find_manifest(store_root, project, env=env)
    stored = artifacts.manifest_path(store_root, project, env)
    return stored if stored.is_file() else None


def _s3_find_manifest(root: str, project: str, *, env: str) -> str | None:
    """Newest run-snapshot manifest under ``<root>/runs/``, else the env manifest.

    One paginated listing plus an existence check (design D2); connectivity
    failures raise :class:`artifacts.ArtifactStoreError` for the route layer.
    """
    bucket, prefix = artifacts.s3_split(root)
    runs_prefix = f"{prefix.rstrip('/')}/runs/" if prefix else "runs/"
    contents, _ = artifacts.list_objects(f"s3://{bucket}/{runs_prefix}")
    manifests = [
        obj
        for obj in contents
        if str(obj.get("Key", "")).endswith("/manifest.json")
        and obj.get("LastModified")
        and str(obj["Key"])[len(runs_prefix) :].count("/") == 2
    ]
    if manifests:
        newest = max(manifests, key=lambda obj: obj["LastModified"])
        return f"s3://{bucket}/{newest['Key']}"
    stored = artifacts.join_location(root, project, env, "manifest.json")
    return str(stored) if artifacts.object_exists(str(stored)) else None


def _load_manifest(path: Path | str) -> Json | None:
    """Parsed manifest dict, or None (design D2: both storage backends).

    Filesystem paths are cached until mtime changes; ``s3://`` objects are
    fetched per call — the parse cache is keyed on local mtime and has no
    cheap freshness signal over the store (D3 accepts per-file fetches at
    MVP scale). Store connectivity raises :class:`artifacts.ArtifactStoreError`
    so the route layer maps it to ``store_unavailable``; absent or
    malformed content still degrades to None (the 404 signal).
    """
    if artifacts.is_s3_uri(str(path)):
        text = artifacts.read_text(str(path))
        if text is None:
            log.warning("manifest absent at %s", path)
            return None
        try:
            raw = json.loads(text)
        except ValueError as exc:
            log.warning("manifest unreadable at %s: %s", path, exc)
            return None
        if not isinstance(raw, dict):
            log.warning("unexpected manifest shape at %s", path)
            return None
        return raw
    local = Path(path)
    try:
        mtime_ns = local.stat().st_mtime_ns
        cached = _PARSE_CACHE.get(local)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        raw = json.loads(local.read_text())
    except (OSError, ValueError) as exc:
        log.warning("manifest unreadable at %s: %s", path, exc)
        return None
    if not isinstance(raw, dict):
        log.warning("unexpected manifest shape at %s", path)
        return None
    if len(_PARSE_CACHE) >= _PARSE_CACHE_LIMIT:
        _PARSE_CACHE.clear()
    _PARSE_CACHE[local] = (mtime_ns, raw)
    return raw


def _strip_node(unique_id: str, meta: Json) -> Json:
    config = meta.get("config")
    materialization = config.get("materialized") if isinstance(config, dict) else None
    resource_type = meta.get("resource_type")
    if not isinstance(resource_type, str) or not resource_type:
        resource_type = unique_id.split(".", 1)[0]  # manifest fallback: id prefix
    name = meta.get("name")
    path = meta.get("original_file_path")
    description = meta.get("description")
    return {
        "id": unique_id,
        "resource_type": resource_type,
        "name": name if isinstance(name, str) else unique_id,
        "path": path if isinstance(path, str) else "",
        "materialization": materialization if isinstance(materialization, str) else None,
        "description": description if isinstance(description, str) else "",
    }


def graph_payload(manifest: Path | str) -> Json | None:
    """Stripped ``{nodes, edges}`` for the Lineage screen, or None (design D2).

    Edges run parent → child, derived from the manifest's ``child_map``;
    nodes cover ``nodes``/``sources``/``exposures`` (models, tests, snapshots,
    sources, exposures all live in one of those three sections).
    """
    raw = _load_manifest(manifest)
    if raw is None:
        return None
    nodes: list[Json] = []
    for section in ("nodes", "sources", "exposures"):
        entries = raw.get(section)
        if not isinstance(entries, dict):
            continue
        for unique_id, meta in entries.items():
            if isinstance(unique_id, str) and isinstance(meta, dict):
                nodes.append(_strip_node(unique_id, meta))
    edges: list[list[str]] = []
    child_map = raw.get("child_map")
    if isinstance(child_map, dict):
        for parent, children in child_map.items():
            if not isinstance(parent, str) or not isinstance(children, list):
                continue
            edges.extend(
                [parent, child] for child in children if isinstance(child, str)
            )
    return {"nodes": nodes, "edges": edges}


# --- blast radius (design D2) -----------------------------------------------


def _child_closure(start: list[str], child_map: dict) -> list[str]:
    """BFS over ``child_map`` from ``start``, visited set, start excluded."""
    seen = set(start)
    order: list[str] = []
    queue = deque(start)
    while queue:
        children = child_map.get(queue.popleft())
        if not isinstance(children, list):
            continue
        for child in children:
            if isinstance(child, str) and child not in seen:
                seen.add(child)
                order.append(child)
                queue.append(child)
    return order


def blast_radius(snapshot: Path | str) -> Json | None:
    """``{modified, downstream}`` for a run snapshot, or None (design D2).

    ``modified`` comes from the persisted ``selection.json`` (dbt's own
    state-diff result); ``downstream`` is its closure over the manifest's
    child relations, excluding the modified set itself — the client
    highlights the union. Missing/malformed selection or manifest → None
    (the 404 signal); selection ids absent from the manifest are tolerated.
    Store connectivity raises :class:`artifacts.ArtifactStoreError` (D2 →
    ``store_unavailable``), never a silent miss.
    """
    selection_path = artifacts.join_location(snapshot, SELECTION_FILE)
    try:
        text = artifacts.read_text(selection_path)
    except OSError:
        # Local read failure on a present file: same degraded 404 as before.
        # Store connectivity (ArtifactStoreError) deliberately propagates.
        return None
    if text is None:
        return None
    try:
        selection = json.loads(text)
    except ValueError:
        return None
    modified = selection.get("modified") if isinstance(selection, dict) else None
    if not isinstance(modified, list) or not all(isinstance(uid, str) for uid in modified):
        log.warning("unexpected selection shape at %s", selection_path)
        return None
    raw = _load_manifest(artifacts.join_location(snapshot, MANIFEST_FILE))
    if raw is None:
        return None
    child_map = raw.get("child_map")
    downstream = _child_closure(
        list(dict.fromkeys(modified)), child_map if isinstance(child_map, dict) else {}
    )
    return {"modified": list(dict.fromkeys(modified)), "downstream": downstream}