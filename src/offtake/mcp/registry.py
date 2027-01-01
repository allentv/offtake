"""The v1 tool registry: names, descriptions, schemas, endpoint mapping (D4).

One plain-data registry shared by every transport (D1): each entry pairs the
tool's public name and description with its committed JSON Schema file under
``schemas/`` (the file contents are what the server advertises — asserted by
test, so the wire contract lives in the repo, not in framework inference),
the mapped endpoint's path (audit label + docs mapping), and the pure
function that builds the request target from validated arguments.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from typing import Any
from urllib.parse import quote

__all__ = ["SPECS", "TOOL_NAMES", "ToolSpec", "spec_for"]

Arguments = dict[str, Any]


@dataclass(frozen=True)
class ToolSpec:
    """One v1 tool: its wire identity, input schema file, and mapped endpoint."""

    name: str
    description: str
    schema_file: str
    route: str  # the mapped endpoint's path — audit label and mapping-table entry
    endpoint: Callable[[Arguments], str]  # validated arguments → request target (path[?query])

    def input_schema(self) -> dict[str, Any]:
        """The committed JSON Schema, verbatim — advertised and enforced."""
        text = (resources.files("offtake.mcp") / "schemas" / self.schema_file).read_text(encoding="utf-8")
        schema: dict[str, Any] = json.loads(text)
        return schema


# --- endpoint builders (the 1:1 mapping, in one place) -----------------------


def _list_runs(arguments: Arguments) -> str:
    job = arguments.get("job")
    return "/api/runs" if not job else f"/api/runs?job={quote(job, safe='')}"


def _run(arguments: Arguments) -> str:
    return f"/api/runs/{quote(arguments['run_id'], safe='')}"


def _run_results(arguments: Arguments) -> str:
    return f"{_run(arguments)}/results"


def _blast_radius(arguments: Arguments) -> str:
    return f"{_run(arguments)}/blast-radius"


def _lineage(arguments: Arguments) -> str:
    return "/api/lineage"


def _catalog(arguments: Arguments) -> str:
    return "/api/catalog"


def _freshness(arguments: Arguments) -> str:
    return "/api/freshness"


def _jobs(arguments: Arguments) -> str:
    return "/api/jobs"


def _health(arguments: Arguments) -> str:
    return "/api/health"


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "list_runs",
        "Run history, newest first — GET /api/runs[?job=name].",
        "list_runs.json",
        "/api/runs",
        _list_runs,
    ),
    ToolSpec(
        "get_run",
        "One run's status and detail — GET /api/runs/{run_id}.",
        "get_run.json",
        "/api/runs/{run_id}",
        _run,
    ),
    ToolSpec(
        "get_run_results",
        "Node results and step logs for a run — GET /api/runs/{run_id}/results.",
        "get_run_results.json",
        "/api/runs/{run_id}/results",
        _run_results,
    ),
    ToolSpec(
        "get_blast_radius",
        "Modified models and their downstream closure for a run — GET /api/runs/{run_id}/blast-radius.",
        "get_blast_radius.json",
        "/api/runs/{run_id}/blast-radius",
        _blast_radius,
    ),
    ToolSpec(
        "get_lineage",
        "Lineage graph from the newest run snapshot, else the prod manifest — GET /api/lineage.",
        "get_lineage.json",
        "/api/lineage",
        _lineage,
    ),
    ToolSpec("get_catalog", "Newest persisted model catalog — GET /api/catalog.", "get_catalog.json", "/api/catalog", _catalog),
    ToolSpec("get_freshness", "Latest freshness snapshot — GET /api/freshness.", "get_freshness.json", "/api/freshness", _freshness),
    ToolSpec("list_jobs", "Job specs from offtake.jobs.yml — GET /api/jobs.", "list_jobs.json", "/api/jobs", _jobs),
    ToolSpec("doctor", "Control-plane liveness probe — GET /api/health.", "doctor.json", "/api/health", _health),
)

TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in SPECS)

SPEC_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in SPECS}


def spec_for(name: str) -> ToolSpec:
    """The registered tool ``name`` — every advertised tool has exactly one entry."""
    return SPEC_BY_NAME[name]
