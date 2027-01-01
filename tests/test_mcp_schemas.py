"""add-mcp-server task 1.2: one committed JSON Schema file per v1 tool.

Each file parses as a JSON Schema declaring ``type: object``, with the
endpoint's required parameters required and its optional query parameters
optional — the file contents are the advertised contract (D4).
"""

from __future__ import annotations

import jsonschema
import pytest

from offtake.mcp.registry import SPECS

V1_TOOL_NAMES = (
    "list_runs",
    "get_run",
    "get_run_results",
    "get_blast_radius",
    "get_lineage",
    "get_catalog",
    "get_freshness",
    "list_jobs",
    "doctor",
)


def test_the_registry_is_exactly_the_nine_v1_tools() -> None:
    assert tuple(spec.name for spec in SPECS) == V1_TOOL_NAMES


@pytest.mark.parametrize("spec", SPECS, ids=lambda spec: spec.name)
def test_each_schema_file_parses_as_an_object_json_schema(spec) -> None:
    schema = spec.input_schema()
    assert schema["type"] == "object"
    jsonschema.Draft202012Validator.check_schema(schema)


def test_run_scoped_tools_require_run_id() -> None:
    by_name = {spec.name: spec.input_schema() for spec in SPECS}
    for name in ("get_run", "get_run_results", "get_blast_radius"):
        assert by_name[name]["required"] == ["run_id"]
        assert "run_id" in by_name[name]["properties"]


def test_list_runs_job_is_optional_and_no_other_tool_requires_arguments() -> None:
    by_name = {spec.name: spec.input_schema() for spec in SPECS}
    assert "job" in by_name["list_runs"]["properties"]
    assert "job" not in by_name["list_runs"].get("required", [])
    for name in ("list_runs", "get_lineage", "get_catalog", "get_freshness", "list_jobs", "doctor"):
        assert by_name[name].get("required", []) in ([], ["run_id"])
    for name in ("get_lineage", "get_catalog", "get_freshness", "list_jobs", "doctor"):
        assert by_name[name]["properties"] == {}
