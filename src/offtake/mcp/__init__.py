"""Offtake MCP facade (add-mcp-server): read-only tools over stdio or streamable-HTTP."""

from __future__ import annotations

from .registry import SPECS, TOOL_NAMES
from .server import build_server

__all__ = ["SPECS", "TOOL_NAMES", "build_server"]
