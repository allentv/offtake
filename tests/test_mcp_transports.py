"""add-mcp-server tasks 3.1-3.3: two transports, one tool surface (D1).

3.1 spawns the real ``python -m offtake.mcp`` and drives initialize →
tools/list → tools/call over the stdio pipes; 3.2 posts the same sequence to
the streamable-HTTP endpoint and asserts plain JSON (the D1 expectation,
checked, not assumed); 3.3 compares the two surfaces and the payloads of the
same call against the same fixture state.
"""

from __future__ import annotations

import json
import selectors
import subprocess
import sys
from pathlib import Path
from typing import Any, Self

import pytest
from mcp_support import HttpSession, launch_env, tool_payload
from mcp_types.version import LATEST_HANDSHAKE_VERSION
from starlette.testclient import TestClient

from offtake.mcp import build_server
from offtake.mcp.registry import TOOL_NAMES


class StdioSession:
    """Line-delimited JSON-RPC over the entry point's stdin/stdout."""

    def __init__(self, env: dict[str, str], cwd: Path) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "offtake.mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
            cwd=str(cwd),
        )
        self._next_id = 0
        self._selector = selectors.DefaultSelector()
        assert self.proc.stdout is not None
        self._selector.register(self.proc.stdout, selectors.EVENT_READ)

    def _take_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def _receive(self, timeout: float = 30.0) -> dict[str, Any]:
        if not self._selector.select(timeout):
            self.proc.kill()
            self.proc.wait()
            raise AssertionError(f"timed out waiting for the MCP server; stderr:\n{self._stderr()}")
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        if not line:
            raise AssertionError(f"MCP server exited with {self.proc.poll()}; stderr:\n{self._stderr()}")
        return json.loads(line)

    def _stderr(self) -> str:
        assert self.proc.stderr is not None
        return self.proc.stderr.read()

    def initialize(self) -> dict[str, Any]:
        response = self.request(
            "initialize",
            {
                "protocolVersion": LATEST_HANDSHAKE_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mcp-tests", "version": "0"},
            },
        )
        self.notify("notifications/initialized")
        return response

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self._take_id()
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        while True:
            message = self._receive()
            if message.get("id") == request_id:
                assert "error" not in message, message
                return message["result"]

    def notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._selector.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _stdio_server(env: dict[str, str], cwd: Path) -> StdioSession:
    return StdioSession(env, cwd)


def _http_app() -> Any:
    return build_server().http_app(path="/mcp", transport="http", json_response=True)


def _connected(client: TestClient) -> HttpSession:
    session = HttpSession(client)
    session.initialize()
    return session


def _surface(tools: list[dict[str, Any]]) -> list[tuple[str, str, dict[str, Any]]]:
    return sorted((tool["name"], tool["description"], tool["inputSchema"]) for tool in tools)


@pytest.fixture()
def launch(jobs_file: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, str], str]:
    """A launch environment carrying a live agent credential (stdio side)."""
    return launch_env(monkeypatch, jobs_file)


# --- 3.1: stdio transport -----------------------------------------------------


def test_stdio_transport_completes_initialize_list_and_call(launch: tuple[dict[str, str], str]) -> None:
    env, _token = launch
    with _stdio_server(env, Path(env["OFFTAKE_PROJECT_DIR"])) as stdio:
        init = stdio.initialize()
        assert init["protocolVersion"] == LATEST_HANDSHAKE_VERSION
        tools = stdio.request("tools/list")["tools"]
        assert sorted(tool["name"] for tool in tools) == sorted(TOOL_NAMES)
        result = stdio.request("tools/call", {"name": "doctor", "arguments": {}})
        assert result["isError"] is False
        assert json.loads(result["content"][0]["text"]) == {"status": "ok"}


def test_stdio_session_without_a_credential_is_rejected(
    jobs_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, _token = launch_env(monkeypatch, jobs_file, with_token=False)
    with _stdio_server(env, jobs_file.parent) as stdio:
        stdio.initialize()
        result = stdio.request("tools/call", {"name": "doctor", "arguments": {}})
    assert result["isError"] is True
    body = json.loads(result["content"][0]["text"])
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"


# --- 3.2: streamable-HTTP transport, plain JSON -------------------------------


def test_http_transport_answers_plain_json_for_our_tools(launch: tuple[dict[str, str], str]) -> None:
    _env, token = launch
    with TestClient(_http_app()) as client:
        session = _connected(client)
        tools = session.request("tools/list")["tools"]
        assert len(tools) == 9
        result = session.call("list_jobs", headers={"Authorization": f"Bearer {token}"})
        assert result["isError"] is False
        payload = tool_payload(result)
        assert [job["name"] for job in payload["jobs"]] == ["nightly", "on-demand", "ship"]


def test_http_responses_are_json_not_event_stream(launch: tuple[dict[str, str], str]) -> None:
    _env, token = launch
    with TestClient(_http_app()) as client:
        ready = HttpSession(client)
        ready.initialize()
        session_id = ready.session_id
        assert session_id is not None  # initialize set it
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "doctor", "arguments": {}}},
            headers={"mcp-session-id": session_id, "Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        assert "text/event-stream" not in response.headers["content-type"]


# --- 3.3: surface parity ------------------------------------------------------


def test_both_transports_advertise_identical_tool_surfaces(
    launch: tuple[dict[str, str], str]
) -> None:
    env, _token = launch
    with _stdio_server(env, Path(env["OFFTAKE_PROJECT_DIR"])) as stdio:
        stdio.initialize()
        stdio_tools = stdio.request("tools/list")["tools"]
    with TestClient(_http_app()) as client:
        http_tools = _connected(client).request("tools/list")["tools"]
    assert _surface(stdio_tools) == _surface(http_tools)
    assert len(stdio_tools) == 9


def test_same_call_returns_the_same_payload_on_both_transports(
    launch: tuple[dict[str, str], str]
) -> None:
    env, token = launch
    with _stdio_server(env, Path(env["OFFTAKE_PROJECT_DIR"])) as stdio:
        stdio.initialize()
        stdio_result = stdio.request("tools/call", {"name": "list_jobs", "arguments": {}})
    with TestClient(_http_app()) as client:
        http_result = _connected(client).call("list_jobs", headers={"Authorization": f"Bearer {token}"})
    assert tool_payload(stdio_result) == tool_payload(http_result)
