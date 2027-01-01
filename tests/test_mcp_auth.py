"""add-mcp-server tasks 4.1-4.4: authorization delegated to the shared contracts (D3).

The transport enforces bearer presence, validity, ``agent:read`` scope, and a
freshly resolved role before any endpoint contract runs — on streamable-HTTP
(request header) and on stdio (launch environment) alike — and every denial
surfaces as a tool error carrying the uniform envelope.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_support import HttpSession, launch_env, tool_error
from starlette.testclient import TestClient

from offtake import credentials, rbac
from offtake.cli_core import TOKEN_ENV
from offtake.mcp import build_server
from offtake.mcp import handlers as handlers_module
from offtake.mcp.registry import TOOL_NAMES


@pytest.fixture()
def store(jobs_file: Any, monkeypatch: pytest.MonkeyPatch) -> credentials.CredentialStore:
    """Isolated credential store wired like a launch, with no bearer in the environment."""
    launch_env(monkeypatch, jobs_file, with_token=False)
    return credentials.default_store()


@pytest.fixture()
def session() -> Iterator[HttpSession]:
    """A ready streamable-HTTP session (plain-JSON responses, initialize done)."""
    app = build_server().http_app(path="/mcp", transport="http", json_response=True)
    with TestClient(app) as client:
        ready = HttpSession(client)
        ready.initialize()
        yield ready


@pytest.fixture()
def no_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if the facade reaches an endpoint contract before authorizing."""

    def _explode(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the endpoint contract was consulted before authorization")

    monkeypatch.setattr(handlers_module, "route_request", _explode)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _issue(store: credentials.CredentialStore, scopes: tuple[str, ...] = ("agent:read",)) -> str:
    _, token = store.issue("mcp-agent", list(scopes), subject="agent")
    return token


async def _in_memory_call(tool: str) -> Any:
    """A call over the in-process transport — no HTTP request, so the stdio path (env bearer)."""
    async with Client(build_server(), mode="legacy") as client:
        await client.initialize()
        return await client.call_tool(tool, {})


def _in_memory_error(tool: str) -> dict[str, Any]:
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(_in_memory_call(tool))
    body = json.loads(str(excinfo.value))
    assert set(body["error"]) == {"code", "message"}
    return body


# --- 4.1: bearer enforced on the HTTP transport ------------------------------


def test_missing_credential_is_401_and_consults_no_contract(
    store: credentials.CredentialStore, no_contract: None, session: HttpSession
) -> None:
    body = tool_error(session.call("list_jobs"))
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("kind", ["malformed", "revoked"])
def test_invalid_or_revoked_credentials_are_401(
    kind: str, store: credentials.CredentialStore, no_contract: None, session: HttpSession
) -> None:
    token = _issue(store)
    if kind == "revoked":
        store.revoke(store.list()[0]["id"])
        presented = token  # still presented verbatim; the contract now refuses it
    else:
        presented = "garbage-token"
    body = tool_error(session.call("list_jobs", headers=_bearer(presented)))
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"


def test_credential_without_agent_read_is_denied_with_the_uniform_envelope(
    store: credentials.CredentialStore, no_contract: None, session: HttpSession
) -> None:
    token = _issue(store, scopes=("artifacts:read",))
    body = tool_error(session.call("list_jobs", headers=_bearer(token)))
    assert body["status"] == 403
    assert body["error"]["code"] == "insufficient_scope"
    assert "agent:read" in body["error"]["message"]


# --- 4.2: roles resolved fresh per request -----------------------------------


def test_role_change_applies_on_the_next_call_with_the_same_credential(
    store: credentials.CredentialStore, session: HttpSession
) -> None:
    token = _issue(store)
    first = session.call("list_jobs", headers=_bearer(token))
    assert first["isError"] is False
    rbac.revoke_role("agent")  # the role changes in add-rbac state; the credential does not
    second = session.call("list_jobs", headers=_bearer(token))
    body = tool_error(second)
    assert body["status"] == 403
    assert body["error"]["code"] == "insufficient_scope"


# --- 4.3: the stdio launch environment takes the same path -------------------


def test_stdio_launch_without_a_credential_is_rejected_before_any_contract(
    store: credentials.CredentialStore, no_contract: None
) -> None:
    body = _in_memory_error("doctor")
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"


def test_stdio_launch_with_an_invalid_credential_is_rejected_before_any_contract(
    store: credentials.CredentialStore, no_contract: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(TOKEN_ENV, "otk_dead_butef")
    body = _in_memory_error("doctor")
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"


# --- 4.4: no v1 tool is reachable without valid credential + agent:read ------


@pytest.mark.parametrize("tool", TOOL_NAMES)
def test_no_v1_tool_is_reachable_over_http_without_a_credential(
    tool: str, store: credentials.CredentialStore, no_contract: None, session: HttpSession
) -> None:
    body = tool_error(session.call(tool))
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("tool", TOOL_NAMES)
def test_no_v1_tool_is_reachable_over_http_without_agent_read(
    tool: str, store: credentials.CredentialStore, no_contract: None, session: HttpSession
) -> None:
    token = _issue(store, scopes=("artifacts:read",))
    body = tool_error(session.call(tool, headers=_bearer(token)))
    assert body["status"] == 403
    assert body["error"]["code"] == "insufficient_scope"


@pytest.mark.parametrize("tool", TOOL_NAMES)
def test_no_v1_tool_is_reachable_over_stdio_without_a_credential(
    tool: str, store: credentials.CredentialStore, no_contract: None
) -> None:
    body = _in_memory_error(tool)
    assert body["status"] == 401
    assert body["error"]["code"] == "unauthorized"
