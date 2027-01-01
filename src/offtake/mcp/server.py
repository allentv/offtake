"""One FastMCP server over one tool registry — both transports share it (D1/D5).

The framework provides ``initialize``, ``notifications/initialized``, ``ping``,
``tools/list``, and ``tools/call``; this module only registers the nine v1
tools with their committed input schemas (D4). Building is side-effect free —
the entry point in :mod:`offtake.mcp.__main__` decides how to run it.
"""

from __future__ import annotations

from fastmcp import FastMCP

from .. import __version__
from .handlers import FacadeTool
from .registry import SPECS

__all__ = ["INSTRUCTIONS", "build_server"]

INSTRUCTIONS = (
    "Offtake control plane, read-only: every tool is the mapped /api endpoint's JSON, "
    "passed through unmodified. Requires a machine credential (OFFTAKE_TOKEN) whose "
    "scopes include agent:read and a role holding 'read'."
)


def build_server() -> FastMCP:
    """Assemble the MCP server: nine tools, advertised schemas straight from files."""
    server = FastMCP("offtake", instructions=INSTRUCTIONS, version=__version__)
    for spec in SPECS:
        # D4: the advertised inputSchema IS the committed file, not a derivation.
        server.add_tool(
            FacadeTool(name=spec.name, description=spec.description, parameters=spec.input_schema())
        )
    return server
