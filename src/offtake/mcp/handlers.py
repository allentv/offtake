"""v1 tool handlers: authorize → validate → one ``route_request`` call → pass-through (D2).

``FacadeTool.run`` executes the same four steps in the same order for every
registered tool:

1. **Authorize** at the transport (the D3 seam), before any input is even
   looked at — a denied call surfaces the uniform envelope whatever its
   arguments are.
2. **Validate** the arguments against the tool's committed JSON Schema (D4) —
   the advertised schema is also the enforced one, so a bad invocation fails
   with the uniform ``invalid_request`` envelope, never a framework error.
3. **Route** one ``route_request`` GET to the mapped endpoint, forwarding the
   bearer so the endpoint's own guard re-derives the same verdict.
4. **Pass through** the contract's payload unmodified; non-2xx results become
   tool errors carrying the contract's envelope verbatim.

Nothing else lives here — any extra logic would duplicate a contract
instead of calling it. The tool objects are :class:`fastmcp.tools.Tool`
instances rather than decorated functions so that argument validation runs
where this module orders it (after authorization), against the committed
schema file rather than a derived signature.
"""

from __future__ import annotations

import asyncio
from typing import Any

import jsonschema
from fastmcp.tools import Tool, ToolResult

from .. import credentials
from ..webapi import route_request
from . import auth
from .errors import deny, tool_error
from .registry import ToolSpec, spec_for

__all__ = ["FacadeTool"]

Arguments = dict[str, Any]


def _validate(spec: ToolSpec, arguments: Arguments) -> None:
    """Enforce the committed input schema — the same document the server advertises."""
    validator = jsonschema.Draft202012Validator(spec.input_schema())
    error = next(iter(validator.iter_errors(arguments)), None)
    if error is not None:
        deny(400, "invalid_request", f"invalid arguments for {spec.name}: {error.message}")


class FacadeTool(Tool):
    """One v1 tool: the whole facade, looked up from the registry by name."""

    async def run(self, arguments: Arguments) -> ToolResult:
        spec = spec_for(self.name)
        token = auth.authorize(f"GET {spec.route}")
        _validate(spec, arguments)
        target = spec.endpoint(arguments)
        status, payload = await asyncio.to_thread(
            route_request,
            "GET",
            target,
            headers={"Authorization": f"Bearer {token}"},
            store=credentials.default_store(),
        )
        if 200 <= status < 300:
            return self.convert_result(payload)
        raise tool_error(status, payload)
