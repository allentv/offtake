"""dbt-output adapters for the develop loop (add-develop-preview; contract-tested).

Everything dbt writes — stdout rows, ``run_results.json``, ``sources.json``,
the compiled-SQL layout, stderr's ``Errors and Warnings`` block — is parsed
here and nowhere else, so the API payload shapes stay fixed while dbt's
internals (version-sensitive) are absorbed in one place. The fixtures in
``tests/test_develop_adapter.py`` pin every shape to what dbt-oss 2.0.15
(the runner's pin, runner/Dockerfile) actually produced against a throwaway
copy of examples/sample_project:

- ``dbt show --output json --quiet`` prints exactly a JSON array of row
  objects on stdout; banners/advisories may surround it, so the adapter
  falls back to a line scan.
- compile failures: ``run_results.json`` carries ``{"unique_id", "status":
  "error", "message": "Compilation Error"}`` — the real detail lives in
  stderr's ``[error] ...`` lines, appended to the single-entry message.
- freshness: results land in ``sources.json`` (statuses ``Pass``/``Warn``/
  ``Error``) while run_results stays empty; an ``Error`` status makes dbt
  exit non-zero, so error statuses surface as ``ok: false`` errors under
  the exit-0-is-ok contract.
- compiled SQL: the manifest node's ``compiled_code``, falling back to
  ``<target-path>/compiled/<project_name>/<original_file_path>``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .webapi.payloads import Json

__all__ = [
    "MAX_RESPONSE_BYTES",
    "adapt_freshness",
    "adapt_show",
]

#: Preview response byte cap — tail rows are dropped until a payload fits.
MAX_RESPONSE_BYTES = 1024 * 1024

_UID_RE = re.compile(r"source\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+")


def adapt_show(stdout: str) -> list[Json] | None:
    """Rows from ``dbt show --output json`` stdout, or None when unrecognizable.

    With ``--quiet`` dbt-oss 2.0.15 prints exactly one JSON array of row
    objects; advisories or banners may surround it, so a failed whole-output
    parse falls back to scanning lines that begin a JSON array/object.
    """
    text = stdout.strip()
    if text:
        try:
            rows = _rows_of(json.loads(text))
        except ValueError:
            rows = None
        if rows is not None:
            return rows
    for line in stdout.splitlines():
        stripped = line.strip()
        if not stripped.startswith(("[", "{")):
            continue
        try:
            rows = _rows_of(json.loads(stripped))
        except ValueError:
            continue
        if rows is not None:
            return rows
    return None


def _rows_of(data: object) -> list[Json] | None:
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return [dict(row) for row in data]
    return None


def adapt_freshness(scratch: Path, manifest: Json) -> list[Json]:
    """Freshness results as ``[{"source", "status"}]`` (status lowercased).

    dbt-oss 2.0.15 writes freshness results to ``sources.json`` (run_results
    carries an always-empty results list); the unique_id maps through the
    parsed manifest to the source's name.
    """
    results = _read_results(scratch / "sources.json") or _read_results(scratch / "run_results.json")
    return [
        {"source": _source_name(manifest, str(entry.get("unique_id") or "")), "status": _status(entry.get("status"))}
        for entry in results
    ]


def _status(raw: object) -> str:
    value = str(raw or "").lower()
    return value if value in ("pass", "warn", "error") else "error"  # unknown statuses surface


def _read_results(path: Path) -> list[Json]:
    data = _read_json(path)
    results = data.get("results")
    if not isinstance(results, list):
        return []
    return [entry for entry in results if isinstance(entry, dict)]


def _read_json(path: Path) -> Json:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _node_name(manifest: Json, unique_id: str) -> str:
    if not unique_id:
        return ""
    entry = manifest.get("nodes", {}).get(unique_id) or manifest.get("sources", {}).get(unique_id)
    name = entry.get("name") if isinstance(entry, dict) else None
    return str(name) if name else ""


def _source_name(manifest: Json, unique_id: str) -> str:
    entry = manifest.get("sources", {}).get(unique_id)
    if isinstance(entry, dict) and entry.get("source_name"):
        return str(entry["source_name"])
    parts = unique_id.split(".")
    return parts[2] if unique_id.startswith("source.") and len(parts) >= 4 else unique_id


def _error_lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.startswith("[error]")]


def _strip_error(line: str) -> str:
    return line.removeprefix("[error]").lstrip()


def _tail(text: str, lines: int = 8) -> str:
    kept = [line for line in text.strip().splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


def _run_errors(scratch: Path, manifest: Json, fallback_node: str, stderr: str) -> list[Json]:
    """run_results error entries as ``{node, message}``; [] when there are none.

    dbt-oss 2.0.15 writes a single compile error entry whose message is the
    generic "Compilation Error" — with exactly one entry the stderr detail
    line is appended so the caller sees dbt's actual error message.
    """
    entries = [
        entry for entry in _read_results(scratch / "run_results.json")
        if str(entry.get("status", "")).lower() == "error"
    ]
    if not entries:
        return []
    lines = _error_lines(stderr)
    errors: list[Json] = []
    for entry in entries:
        node = _node_name(manifest, str(entry.get("unique_id") or "")) or fallback_node
        message = str(entry.get("message") or "")
        if len(entries) == 1 and lines:
            detail = _strip_error(lines[0])
            message = f"{message}: {detail}" if message else detail
        errors.append({"node": node, "message": message or "dbt reported an error"})
    return errors


def _stderr_errors(stderr: str, node: str) -> list[Json]:
    lines = _error_lines(stderr)
    if lines:
        return [{"node": node, "message": _strip_error(line)} for line in lines]
    return [{"node": node, "message": _tail(stderr) or "dbt failed without an error message"}]


def _uid_node(manifest: Json, line: str, select: str | None) -> str:
    match = _UID_RE.search(line)
    if match:
        name = _node_name(manifest, match.group(0))
        if name:
            return name
    return select or "project"


def _freshness_errors(results: list[Json], manifest: Json, stderr: str, select: str | None) -> list[Json]:
    lines = _error_lines(stderr)
    if lines:
        return [{"node": _uid_node(manifest, line, select), "message": _strip_error(line)} for line in lines]
    failed = [entry for entry in results if entry.get("status") == "error"]
    if failed:
        return [
            {"node": str(entry.get("source", "source")), "message": "source freshness reported an error status"}
            for entry in failed
        ]
    return _stderr_errors(stderr, select or "project")


def _find_node(manifest: Json, select: str) -> Json | None:
    nodes = manifest.get("nodes", {})
    if isinstance(nodes, dict):
        for entry in nodes.values():
            if isinstance(entry, dict) and entry.get("name") == select:
                return entry
    return None


def _find_source(manifest: Json, select: str) -> Json | None:
    sources = manifest.get("sources", {})
    if isinstance(sources, dict):
        for entry in sources.values():
            if isinstance(entry, dict) and entry.get("source_name") == select:
                return entry
    return None


def _compiled_sql(scratch: Path, manifest: Json, select: str) -> str | None:
    entry = _find_node(manifest, select)
    if not isinstance(entry, dict):
        return None
    for key in ("compiled_code", "compiled_sql"):  # 2.0.15 writes compiled_code
        value = entry.get(key)
        if isinstance(value, str) and value:
            return value
    original = entry.get("original_file_path")
    if isinstance(original, str):
        project_name = str(manifest.get("metadata", {}).get("project_name") or "")
        # Observed layout: <target>/compiled/<project_name>/<original_file_path>;
        # the plain compiled/<original_file_path> is tolerated too.
        candidates = [scratch / "compiled" / project_name / original]
        if project_name:
            candidates.append(scratch / "compiled" / original)
        for path in candidates:
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                continue
    return None


def _cap_rows(payload: Json) -> Json:
    """Drop tail rows until the serialized preview fits the 1 MiB response cap."""
    while len(json.dumps(payload).encode("utf-8")) > MAX_RESPONSE_BYTES and payload["rows"]:
        payload["rows"].pop()
        payload["truncated"] = True
    payload["row_count"] = len(payload["rows"])
    return payload
