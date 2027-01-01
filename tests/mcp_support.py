"""Shared helpers for the add-mcp-server test files (not collected: no ``test_`` prefix).

``launch_env`` wires the MCP seams exactly like a real launch (project dir,
credential store, role, stdio bearer); ``HttpSession`` drives raw JSON-RPC
over one streamable-HTTP session; the two result helpers assert the tool
result's shape before parsing its JSON text.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal, overload

import pytest
from mcp_types.version import LATEST_HANDSHAKE_VERSION
from starlette.testclient import TestClient

from offtake import credentials, rbac
from offtake.cli_core import PROJECT_DIR_ENV, TOKEN_ENV
from offtake.mcp import build_server

__all__ = [
    "HttpSession",
    "http_session",
    "launch_env",
    "tool_error",
    "tool_payload",
]


@overload
def launch_env(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, *, with_token: Literal[False]
) -> tuple[dict[str, str], None]: ...


@overload
def launch_env(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, *, with_token: Literal[True] = True
) -> tuple[dict[str, str], str]: ...


def launch_env(
    monkeypatch: pytest.MonkeyPatch, jobs_file: Path, *, with_token: bool = True
) -> tuple[dict[str, str], str | None]:
    """Wire the MCP seams like a launch: project dir, credential store, a viewer
    role for ``agent``, and (optionally) the bearer in the environment (stdio).
    Returns the environment a subprocess would inherit and the token, if any.
    """
    project_dir = jobs_file.parent
    monkeypatch.setenv(PROJECT_DIR_ENV, str(project_dir))
    store_path = project_dir / "credentials.json"
    monkeypatch.setenv(credentials.STORE_ENV, str(store_path))
    rbac.set_role("agent", "viewer")
    if not with_token:
        monkeypatch.delenv(TOKEN_ENV, raising=False)
        return dict(os.environ), None
    _, token = credentials.CredentialStore(store_path).issue(
        "mcp-agent", ["agent:read"], subject="agent"
    )
    monkeypatch.setenv(TOKEN_ENV, token)
    return dict(os.environ), token


class HttpSession:
    """Raw JSON-RPC over one streamable-HTTP session on the mounted ASGI app."""

    def __init__(self, client: TestClient) -> None:
        self._client = client
        self._session_id: str | None = None
        self._next_id = 0

    @property
    def session_id(self) -> str | None:
        """The streamable-HTTP session id (``mcp-session-id``), once initialized."""
        return self._session_id

    def _take_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _post(self, message: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        session_headers: dict[str, str] = {}
        if self._session_id is not None:
            session_headers["mcp-session-id"] = self._session_id
        if headers:
            session_headers.update(headers)
        return self._client.post("/mcp", json=message, headers=session_headers)

    def initialize(self, protocol_version: str = LATEST_HANDSHAKE_VERSION) -> dict[str, Any]:
        response = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._take_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": protocol_version,
                    "capabilities": {},
                    "clientInfo": {"name": "mcp-tests", "version": "0"},
                },
            }
        )
        assert response.status_code == 200, response.text
        self._session_id = response.headers["mcp-session-id"]
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return response.json()["result"]

    def request(
        self, method: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        response = self._post(
            {"jsonrpc": "2.0", "id": self._take_id(), "method": method, "params": params or {}},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert "error" not in body, body
        return body["result"]

    def call(
        self, tool: str, arguments: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        return self.request("tools/call", {"name": tool, "arguments": arguments or {}}, headers=headers)


@pytest.fixture()
def http_session() -> Iterator[HttpSession]:
    """A ready streamable-HTTP session (initialize already done) with plain-JSON responses."""
    app = build_server().http_app(path="/mcp", transport="http", json_response=True)
    with TestClient(app) as client:
        session = HttpSession(client)
        session.initialize()
        yield session


def tool_error(result: dict[str, Any]) -> dict[str, Any]:
    """Assert the tool call failed and parse its error text: status + uniform envelope."""
    assert result["isError"] is True, result
    body = json.loads(result["content"][0]["text"])
    assert set(body["error"]) == {"code", "message"}  # the uniform envelope
    return body


def tool_payload(result: dict[str, Any]) -> dict[str, Any]:
    """Assert the tool call succeeded and parse its payload (the endpoint's JSON)."""
    assert result["isError"] is False, result
    payload = json.loads(result["content"][0]["text"])
    assert isinstance(payload, dict)
    return payload
