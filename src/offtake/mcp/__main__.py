"""``python -m offtake.mcp`` — the MCP server entry point (transport flag, D1).

``stdio`` (the default) serves local agent processes over line-delimited
JSON-RPC on stdin/stdout; ``http`` serves streamable-HTTP beside ui-api with
plain-JSON responses (D1's expectation, asserted by test) — same registry,
same tools either way (parity holds by construction, D1).
"""

from __future__ import annotations

import argparse
import logging

from .. import rbac
from ..artifacts import ArtifactStoreError
from .server import build_server

log = logging.getLogger(__name__)

HOST = "0.0.0.0"
PORT = 8082  # beside ui-api's 8081 (D7: compose wiring is a note, not this change)
HTTP_PATH = "/mcp"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m offtake.mcp",
        description="Offtake MCP server: read-only control-plane tools over stdio or streamable-HTTP.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default="stdio",
        help="stdio (default) for local agents, http for streamable-HTTP access",
    )
    parser.add_argument("--host", default=HOST, help="http transport bind address")
    parser.add_argument("--port", type=int, default=PORT, help="http transport port")
    args = parser.parse_args(argv)

    try:
        rbac.import_legacy()  # D5 copy-up before load(): legacy local roles → store root
        rbac.load()  # startup: read the role store, seed bootstrap admins once (add-rbac D4)
    except (ArtifactStoreError, OSError) as exc:
        # Boot outlives a store outage (D6): role reads fail closed at request time.
        log.error("role store unreachable at boot — seeding deferred, requests fail closed: %s", exc)
    server = build_server()
    if args.transport == "stdio":
        server.run(transport="stdio", show_banner=False)
        return 0
    server.run(transport="http", host=args.host, port=args.port, path=HTTP_PATH, json_response=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
