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


def find_manifest(mount: Path, project: str, *, env: str = "prod") -> Path | None:
    """Newest run-snapshot manifest, else the local artifact-store manifest.

    Order per design D2: run snapshots first (the graph as of the latest
    run), then the local artifact store's env manifest. s3 roots are out of
    scope for the fallback — no network on the read path.
    """
    runs_root = Path(mount) / "runs"
    if runs_root.is_dir():
        candidates = [path for path in runs_root.glob("*/*/manifest.json") if path.is_file()]
        if candidates:
            return max(candidates, key=lambda path: path.stat().st_mtime)
    root = artifacts.artifacts_root()
    if artifacts.is_s3_uri(root):
        return None
    stored = artifacts.manifest_path(root, project, env)
    return stored if stored.is_file() else None


def _load_manifest(path: Path) -> Json | None:
    """Parsed manifest dict, cached until the file's mtime changes, or None."""
    try:
        mtime_ns = path.stat().st_mtime_ns
        cached = _PARSE_CACHE.get(path)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("manifest unreadable at %s: %s", path, exc)
        return None
    if not isinstance(raw, dict):
        log.warning("unexpected manifest shape at %s", path)
        return None
    if len(_PARSE_CACHE) >= _PARSE_CACHE_LIMIT:
        _PARSE_CACHE.clear()
    _PARSE_CACHE[path] = (mtime_ns, raw)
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


def graph_payload(manifest: Path) -> Json | None:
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


def blast_radius(snapshot: Path) -> Json | None:
    """``{modified, downstream}`` for a run snapshot, or None (design D2).

    ``modified`` comes from the persisted ``selection.json`` (dbt's own
    state-diff result); ``downstream`` is its closure over the manifest's
    child relations, excluding the modified set itself — the client
    highlights the union. Missing/malformed selection or manifest → None
    (the 404 signal); selection ids absent from the manifest are tolerated.
    """
    snapshot = Path(snapshot)
    selection_path = snapshot / SELECTION_FILE
    try:
        selection = json.loads(selection_path.read_text())
    except (OSError, ValueError):
        return None
    modified = selection.get("modified") if isinstance(selection, dict) else None
    if not isinstance(modified, list) or not all(isinstance(uid, str) for uid in modified):
        log.warning("unexpected selection shape at %s", selection_path)
        return None
    raw = _load_manifest(snapshot / MANIFEST_FILE)
    if raw is None:
        return None
    child_map = raw.get("child_map")
    downstream = _child_closure(
        list(dict.fromkeys(modified)), child_map if isinstance(child_map, dict) else {}
    )
    return {"modified": list(dict.fromkeys(modified)), "downstream": downstream}