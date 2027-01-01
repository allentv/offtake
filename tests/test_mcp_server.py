"""add-mcp-server tasks 2.1-2.4: session core, read-only surface, error mapping, wire schemas.

The framework owns the handshake (2.1); every handler is argument
translation → one ``route_request`` call → verbatim pass-through (2.2);
non-2xx results become tool errors carrying the contract's envelope
verbatim (2.3); the advertised ``inputSchema`` is the committed file (2.4).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_types import Tool
from mcp_types.version import LATEST_HANDSHAKE_VERSION

from offtake import artifacts, credentials, rbac
from offtake.cli_core import PROJECT_DIR_ENV, TOKEN_ENV
from offtake.mcp import build_server
from offtake.mcp import handlers as handlers_module
from offtake.mcp.registry import SPECS, TOOL_NAMES
from offtake.webapi import read_routes, route_request, run_routes, runs

# One case per tool (plus list_runs' optional filter): the target each
# handler must build, and against which its result is compared field-for-field.
PASS_THROUGH_CASES = [
    pytest.param("list_runs", {}, "/api/runs", id="list_runs"),
    pytest.param("list_runs", {"job": "nightly"}, "/api/runs?job=nightly", id="list_runs-job"),
    pytest.param("get_run", {"run_id": "r1"}, "/api/runs/r1", id="get_run"),
    pytest.param("get_run_results", {"run_id": "r1"}, "/api/runs/r1/results", id="get_run_results"),
    pytest.param("get_blast_radius", {"run_id": "r1"}, "/api/runs/r1/blast-radius", id="get_blast_radius"),
    pytest.param("get_lineage", {}, "/api/lineage", id="get_lineage"),
    pytest.param("get_catalog", {}, "/api/catalog", id="get_catalog"),
    pytest.param("get_freshness", {}, "/api/freshness", id="get_freshness"),
    pytest.param("list_jobs", {}, "/api/jobs", id="list_jobs"),
    pytest.param("doctor", {}, "/api/health", id="doctor"),
]


@pytest.fixture()
def agent(monkeypatch: pytest.MonkeyPatch, jobs_file: Path) -> str:
    """A live ``agent:read`` credential wired like a stdio launch; viewer role."""
    project_dir = jobs_file.parent
    monkeypatch.setenv(PROJECT_DIR_ENV, str(project_dir))
    monkeypatch.setenv(credentials.STORE_ENV, str(project_dir / "credentials.json"))
    _, token = credentials.default_store().issue("mcp-agent", ["agent:read"], subject="agent")
    monkeypatch.setenv(TOKEN_ENV, token)
    rbac.set_role("agent", "viewer")
    return token


@pytest.fixture()
def canned_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A distinct payload per mapped endpoint, through each handler module's
    own monkeypatch seam — a mis-built target then mismatches the payload."""
    monkeypatch.setattr(
        runs,
        "list_runs",
        lambda job=None: [{"dag_run_id": "r1", "dag_id": "nightly", "state": "success", "run_type": "manual"}],
    )
    monkeypatch.setattr(
        runs,
        "find_run",
        lambda run_id: {"dag_run_id": run_id, "dag_id": "nightly", "state": "success"},
    )
    monkeypatch.setattr(runs, "list_run_steps", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        run_routes,
        "_run_results",
        lambda run_id, store_root: (200, {"run_id": run_id, "results": [{"status": "pass"}], "logs": {"t": "ok"}}),
    )
    monkeypatch.setattr(
        run_routes,
        "_blast_radius",
        lambda run_id, store_root: (
            200,
            {"run_id": run_id, "modified": ["model.proj.orders"], "downstream": ["model.proj.customers"]},
        ),
    )
    monkeypatch.setattr(
        read_routes,
        "_lineage_graph",
        lambda store_root: (200, {"nodes": {"model.proj.orders": {}}, "child_map": {}}),
    )
    monkeypatch.setattr(
        read_routes,
        "_catalog",
        lambda store_root: (200, {"nodes": {"model.proj.orders": {"unique_id": "model.proj.orders"}}}),
    )
    monkeypatch.setattr(
        read_routes,
        "_freshness",
        lambda store_root: (200, {"produced_at": "2026-12-31T00:00:00Z", "results": [{"name": "src"}]}),
    )


async def _list_tools() -> list[Tool]:
    async with Client(build_server(), mode="legacy") as client:
        await client.initialize()
        return list(await client.list_tools())


async def _call(tool: str, arguments: dict[str, Any] | None = None) -> Any:
    async with Client(build_server(), mode="legacy") as client:
        await client.initialize()
        return await client.call_tool(tool, arguments or {})


def _call_tool(tool: str, arguments: dict[str, Any] | None = None) -> Any:
    return asyncio.run(_call(tool, arguments))


def _tool_error(tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Invoke a tool and parse its tool-error text: ``{"status", "error": {code, message}}``."""
    with pytest.raises(ToolError) as excinfo:
        _call_tool(tool, arguments)
    body = json.loads(str(excinfo.value))
    assert set(body["error"]) == {"code", "message"}  # the uniform envelope
    return body


# --- 2.1: session core -------------------------------------------------------


def test_initialize_pins_the_pinned_mcp_spec_version() -> None:
    async def handshake() -> str:
        async with Client(build_server(), mode="legacy") as client:
            init = await client.initialize()
            return init.protocol_version

    assert asyncio.run(handshake()) == LATEST_HANDSHAKE_VERSION


def test_tools_list_returns_exactly_the_nine_v1_tools() -> None:
    names = {tool.name for tool in asyncio.run(_list_tools())}
    assert names == set(TOOL_NAMES)
    assert not names & {"trigger_ci", "rerun", "approve_apply"}  # no write tools in v1


# --- 2.2: one contract call, verbatim pass-through ----------------------------


@pytest.mark.parametrize(("tool", "arguments", "target"), PASS_THROUGH_CASES)
def test_tool_result_equals_the_mapped_endpoint_payload(
    tool: str, arguments: dict[str, Any], target: str, agent: str, canned_contracts: None
) -> None:
    status, expected = route_request("GET", target)
    assert status == 200
    result = _call_tool(tool, arguments)
    assert not result.is_error
    assert result.data == expected


# --- 2.3: non-2xx → tool error with the envelope verbatim --------------------


def test_unknown_run_is_a_not_found_tool_error(agent: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs, "find_run", lambda run_id: None)
    body = _tool_error("get_run", {"run_id": "nope"})
    assert body["status"] == 404
    assert body["error"] == {"code": "not_found", "message": "unknown run: 'nope'"}


def test_missing_lineage_snapshot_is_the_endpoints_404_envelope(
    agent: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "empty-store"))
    body = _tool_error("get_lineage")
    assert body["status"] == 404
    assert body["error"] == {"code": "not_found", "message": "no lineage manifest available"}


def test_missing_catalog_snapshot_is_the_endpoints_404_envelope(
    agent: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "empty-store"))
    body = _tool_error("get_catalog")
    assert body["status"] == 404
    assert body["error"] == {"code": "not_found", "message": "no catalog available"}


def test_wrong_method_is_the_method_not_allowed_tool_error(
    agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, envelope = route_request("POST", "/api/lineage")
    assert status == 405
    assert envelope["error"]["code"] == "method_not_allowed"
    monkeypatch.setattr(handlers_module, "route_request", lambda *args, **kwargs: (status, envelope))
    body = _tool_error("get_lineage")
    assert body == {"status": 405, **envelope}


# --- validation: the advertised schema is the enforced one -------------------


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        pytest.param("get_run", {}, id="missing-required-run_id"),
        pytest.param("doctor", {"bogus": 1}, id="unexpected-argument"),
    ],
)
def test_arguments_failing_the_committed_schema_are_a_uniform_invalid_request(
    tool: str, arguments: dict[str, Any], agent: str
) -> None:
    body = _tool_error(tool, arguments)
    assert body["status"] == 400
    assert body["error"]["code"] == "invalid_request"


# --- 2.4: advertised inputSchema == committed file ---------------------------


def test_advertised_input_schema_is_the_committed_file() -> None:
    by_name = {tool.name: tool for tool in asyncio.run(_list_tools())}
    for spec in SPECS:
        advertised = by_name[spec.name]
        assert advertised.input_schema == spec.input_schema()
        assert advertised.description == spec.description


def test_get_run_marks_run_id_required_and_list_runs_marks_job_optional() -> None:
    by_name = {tool.name: tool.input_schema for tool in asyncio.run(_list_tools())}
    assert by_name["get_run"]["required"] == ["run_id"]
    assert "job" not in by_name["list_runs"].get("required", [])
