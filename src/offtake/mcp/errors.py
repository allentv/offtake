"""Uniform error envelope → MCP tool error mapping (add-mcp-server).

A tool error's text is one JSON document: the response ``status`` plus the
contract's own ``{"error": {"code", "message"}}`` envelope, verbatim — the
facade invents no codes and renames no messages.
"""

from __future__ import annotations

import json
from typing import Any, NoReturn

from fastmcp.exceptions import ToolError

Json = dict[str, Any]


def tool_error(status: int, payload: Json) -> ToolError:
    """The tool error for a non-2xx ``(status, envelope)`` result."""
    return ToolError(json.dumps({"status": status, **payload}))


def deny(status: int, code: str, message: str) -> NoReturn:
    """Raise the uniform envelope as a tool error — the transport-level verdicts (D3)."""
    raise tool_error(status, {"error": {"code": code, "message": message}})
