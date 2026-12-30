"""CI report contract: one origin, one report dict, two renderings (design D7).

``load_report`` reads ``run_results.json`` and an optional ``selection.json``
from exactly one origin — a local artifact directory (``--from``, default
``target/``) or a run id fetched from the ui-api run-artifact endpoints
(``--run``) — and builds the versioned report dict validated against the
committed schema ``schemas/ci-report.schema.json``. JSON serializes the dict;
markdown (``render_markdown``) is a pure rendering of it: verdict, counts,
failing nodes, and selection rows, nothing else.

Missing or unparseable inputs raise :class:`ReportError`; the CLI maps that
to exit 2 with the offending input named on stderr. The report itself is
produced (exit 0) whatever its verdict.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, overload

SCHEMA_VERSION = 1

#: statuses that make the verdict fail (spec: fail iff fail/error)
FAIL_STATUSES = frozenset({"fail", "error"})

#: counts buckets, in report order
COUNT_KEYS = ("total", "pass", "fail", "error", "warn", "skipped", "other")

#: dbt status -> counts bucket (unknown statuses fall into "other")
_STATUS_BUCKETS = {
    "pass": "pass",
    "success": "pass",
    "fail": "fail",
    "error": "error",
    "warn": "warn",
    "skipped": "skipped",
}

_SELECTION_KEYS = ("modified", "modified_downstream")

_FETCH_TIMEOUT_SECONDS = 10


class ReportError(Exception):
    """A report input is missing or unparseable (CLI exit 2)."""


def load_report(
    *,
    from_dir: Path | str | None = None,
    run_id: str | None = None,
    api_base: str | None = None,
    project: str,
    pr: int | None,
) -> dict[str, Any]:
    """Build the report dict from exactly one origin.

    ``from_dir`` reads ``run_results.json`` (+ optional ``selection.json``)
    from a directory; ``run_id`` fetches both via
    ``GET {api_base}/api/runs/{run_id}/artifacts/{name}``. The two are
    mutually exclusive; a missing ``selection.json`` yields ``selection=None``.
    """
    if run_id is not None and from_dir is not None:
        raise ReportError("specify one origin only: --from <dir> or --run <id>, not both")
    if run_id is not None:
        if not api_base:
            raise ReportError("no API base URL for --run (set --api-url or OFFTAKE_API_URL)")
        results, selection = _load_run_origin(run_id, api_base)
    else:
        results, selection = _load_dir_origin(Path(from_dir) if from_dir is not None else Path("target"))
    return build_report(results, selection, project=project, pr=pr)


def build_report(
    results: list[dict[str, Any]],
    selection: dict[str, list[str]] | None,
    *,
    project: str,
    pr: int | None,
) -> dict[str, Any]:
    """Assemble the versioned report dict from parsed inputs."""
    counts = {key: 0 for key in COUNT_KEYS}
    counts["total"] = len(results)
    for entry in results:
        counts[_STATUS_BUCKETS.get(entry["status"], "other")] += 1
    verdict = "fail" if any(entry["status"] in FAIL_STATUSES for entry in results) else "pass"
    return {
        "schema_version": SCHEMA_VERSION,
        "project": project,
        "pr": pr,
        "verdict": verdict,
        "results": results,
        "counts": counts,
        "selection": selection,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render the report dict: verdict, counts, failing nodes, selection rows — nothing else."""
    lines = [f"Verdict: {report['verdict']}", "Counts:"]
    lines += [f"- {key}: {value}" for key, value in report["counts"].items()]
    failing = [entry for entry in report["results"] if entry["status"] in FAIL_STATUSES]
    if failing:
        lines.append("Failing nodes:")
        lines += [f"- {entry['unique_id']}: {entry['status']}" for entry in failing]
    else:
        lines.append("Failing nodes: none")
    selection = report["selection"]
    if selection is None:
        lines.append("Selection: none recorded")
    else:
        lines.append("Selection:")
        lines += [f"- {key}: {', '.join(selection[key])}" for key in _SELECTION_KEYS]
    return "\n".join(lines)


# --- origins ----------------------------------------------------------------


def _load_dir_origin(from_dir: Path) -> tuple[list[dict[str, Any]], dict[str, list[str]] | None]:
    results_path = from_dir / "run_results.json"
    results = _parse_run_results(_read_json(results_path, required=True), str(results_path))
    selection_path = from_dir / "selection.json"
    raw_selection = _read_json(selection_path, required=False)
    selection = _parse_selection(raw_selection, str(selection_path)) if raw_selection is not None else None
    return results, selection


def _load_run_origin(run_id: str, api_base: str) -> tuple[list[dict[str, Any]], dict[str, list[str]] | None]:
    base = api_base.rstrip("/")
    raw_results = _fetch_artifact(base, run_id, "run_results.json")
    if raw_results is None:
        url = f"{base}/api/runs/{run_id}/artifacts/run_results.json"
        raise ReportError(f"missing input: run_results.json for run {run_id} (GET {url})")
    results = _parse_run_results(raw_results, f"run_results.json (run {run_id})")
    raw_selection = _fetch_artifact(base, run_id, "selection.json")
    if raw_selection is None:
        selection = None
    else:
        selection = _parse_selection(raw_selection, f"selection.json (run {run_id})")
    return results, selection


def _fetch_artifact(base: str, run_id: str, name: str) -> dict[str, Any] | None:
    """GET one run artifact; None on 404 (absent artifact), ReportError otherwise."""
    from offtake.cli import api_headers  # deferred: cli imports this module

    url = f"{base}/api/runs/{run_id}/artifacts/{name}"
    request = urllib.request.Request(url, headers=api_headers())
    try:
        with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_SECONDS) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise ReportError(f"could not fetch {name} from {url}: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ReportError(f"could not fetch {name} from {url}: {exc}") from None
    try:
        raw = json.loads(body)
    except ValueError as exc:
        raise ReportError(f"unparseable input: {name} from {url} ({exc})") from None
    if not isinstance(raw, dict):
        raise ReportError(f"unparseable input: {name} from {url} (expected a JSON object)")
    return raw


# --- input parsing ----------------------------------------------------------


@overload
def _read_json(path: Path, *, required: Literal[True]) -> dict[str, Any]: ...


@overload
def _read_json(path: Path, *, required: Literal[False]) -> dict[str, Any] | None: ...


def _read_json(path: Path, *, required: bool) -> dict[str, Any] | None:
    try:
        text = path.read_text()
    except FileNotFoundError:
        if required:
            raise ReportError(f"missing input: {path}") from None
        return None
    except OSError as exc:
        raise ReportError(f"unreadable input: {path} ({exc})") from None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ReportError(f"unparseable input: {path} ({exc})") from None
    if not isinstance(raw, dict):
        raise ReportError(f"unparseable input: {path} (expected a JSON object)")
    return raw


def _parse_run_results(raw: dict[str, Any], name: str) -> list[dict[str, Any]]:
    results = raw.get("results")
    if not isinstance(results, list) or not all(isinstance(entry, dict) for entry in results):
        raise ReportError(f"unparseable input: {name} (expected a results array)")
    parsed: list[dict[str, Any]] = []
    for entry in results:
        unique_id = entry.get("unique_id")
        status = entry.get("status")
        message = entry.get("message")
        if not isinstance(unique_id, str) or not isinstance(status, str):
            raise ReportError(f"unparseable input: {name} (result entry needs string unique_id and status)")
        if message is not None and not isinstance(message, str):
            raise ReportError(f"unparseable input: {name} (result message must be a string or null)")
        parsed.append({"unique_id": unique_id, "status": status, "message": message})
    return parsed


def _parse_selection(raw: dict[str, Any], name: str) -> dict[str, list[str]]:
    parsed: dict[str, list[str]] = {}
    for key in _SELECTION_KEYS:
        value = raw.get(key)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ReportError(f"unparseable input: {name} (expected a {key} array of unique ids)")
        parsed[key] = value
    return parsed
