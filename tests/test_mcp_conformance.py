"""add-mcp-server tasks 5.1-5.2: protocol conformance and facade stability.

5.1 drives the server with the official MCP Python SDK through **both**
transports and pins that the SDK is a dev-only dependency (runtime deps in
``pyproject.toml`` untouched). 5.2 proves the facade-stability rule: tool
names, input schemas, results, and error codes are identical across sessions
negotiated at different supported MCP spec versions, and an unsupported
client version is pinned to the server's.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp_support import HttpSession, launch_env, tool_error, tool_payload
from mcp_types import TextContent
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, LATEST_HANDSHAKE_VERSION
from starlette.testclient import TestClient

from offtake.mcp import build_server
from offtake.mcp.registry import TOOL_NAMES
from offtake.webapi import runs


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _http_app() -> Any:
    return build_server().http_app(path="/mcp", transport="http", json_response=True)


# --- 5.1: official SDK conformance, both transports --------------------------


def test_the_official_sdk_is_a_dev_dependency_only() -> None:
    pyproject = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert "mcp" in {_requirement_name(dep) for dep in pyproject["dependency-groups"]["dev"]}
    assert "mcp" not in {_requirement_name(dep) for dep in pyproject["project"]["dependencies"]}


def _requirement_name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement)
    assert match is not None, requirement
    return match.group(0).lower()


def test_official_sdk_client_drives_the_stdio_transport(
    jobs_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _token = launch_env(monkeypatch, jobs_file)
    params = StdioServerParameters(command=sys.executable, args=["-m", "offtake.mcp"], env=env)

    async def drive() -> tuple[Any, Any, Any]:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            init = await client.initialize()
            tools = await client.list_tools()
            result = await client.call_tool("doctor", {})
            return init, tools, result

    init, tools, result = asyncio.run(drive())
    assert init.protocol_version == LATEST_HANDSHAKE_VERSION
    assert {tool.name for tool in tools.tools} == set(TOOL_NAMES)
    assert not result.is_error
    content = result.content[0]
    assert isinstance(content, TextContent)
    assert json.loads(content.text) == {"status": "ok"}


def test_official_sdk_client_drives_the_streamable_http_transport(
    jobs_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env, token = launch_env(monkeypatch, jobs_file)
    app = _http_app()

    async def drive() -> tuple[Any, Any, Any]:
        transport = httpx2.ASGITransport(app=app)
        async with (
            httpx2.AsyncClient(transport=transport, base_url="http://mcp.test", headers=_bearer(token)) as http,
            app.router.lifespan_context(app),
            streamable_http_client("http://mcp.test/mcp", http_client=http) as (read, write),
            ClientSession(read, write) as client,
        ):
            init = await client.initialize()
            tools = await client.list_tools()
            result = await client.call_tool("list_jobs", {})
            return init, tools, result

    init, tools, result = asyncio.run(drive())
    assert init.protocol_version == LATEST_HANDSHAKE_VERSION
    assert {tool.name for tool in tools.tools} == set(TOOL_NAMES)
    assert not result.is_error
    content = result.content[0]
    assert isinstance(content, TextContent)
    payload = json.loads(content.text)
    assert [job["name"] for job in payload["jobs"]] == ["nightly", "on-demand", "ship"]


# --- 5.2: spec-version independence ------------------------------------------


def _version_surface(session: HttpSession, token: str) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    tools = session.request("tools/list")["tools"]
    surface = sorted((tool["name"], tool["description"], tool["inputSchema"]) for tool in tools)
    error = tool_error(session.call("get_run", {"run_id": "nope"}, headers=_bearer(token)))
    payload = tool_payload(session.call("list_jobs", headers=_bearer(token)))
    return surface, error, payload


def test_tool_surface_is_identical_across_supported_spec_versions(
    jobs_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env, token = launch_env(monkeypatch, jobs_file)
    monkeypatch.setattr(runs, "find_run", lambda run_id: None)  # the shared error case
    oldest, newest = HANDSHAKE_PROTOCOL_VERSIONS[0], LATEST_HANDSHAKE_VERSION
    assert oldest != newest
    with TestClient(_http_app()) as client:
        old_session = HttpSession(client)
        old_init = old_session.initialize(oldest)
        new_session = HttpSession(client)
        new_init = new_session.initialize(newest)
        assert old_init["protocolVersion"] == oldest
        assert new_init["protocolVersion"] == newest
        old_surface = _version_surface(old_session, token)
        new_surface = _version_surface(new_session, token)
    assert old_surface == new_surface


def test_an_unsupported_client_version_is_pinned_to_the_servers_version() -> None:
    with TestClient(_http_app()) as client:
        session = HttpSession(client)
        init = session.initialize("1999-01-01")
    assert init["protocolVersion"] == LATEST_HANDSHAKE_VERSION
