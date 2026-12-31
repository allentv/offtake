"""HTTP adapter: the programmatic uvicorn launcher and the ``main`` entry point.

adopt-fastapi-stack D5: one worker, sync handlers, port 8081 — the same
process model the stdlib ``ThreadingHTTPServer`` had, now serving the
FastAPI app directly. ``python -m offtake.webapi`` is unchanged.
"""

from __future__ import annotations

import logging
from pathlib import Path

import uvicorn

from .. import audit, rbac
from .app import get_app
from .payloads import default_jobs_file

log = logging.getLogger(__name__)

HOST = "0.0.0.0"
PORT = 8081


def serve(jobs_file: Path | None = None, *, host: str = HOST, port: int = PORT) -> None:
    """Run the control-plane API until interrupted (one worker process)."""
    app = get_app()
    # The one seam the real server path carries process-wide: uvicorn has
    # no per-request keyword arguments, so the launcher parks it on
    # app.state where ``seams.seam`` reads it as a fallback.
    app.state.jobs_file = jobs_file if jobs_file is not None else default_jobs_file()
    log.info("listening on %s:%s (jobs file: %s)", host, port, app.state.jobs_file)
    # log_config=None keeps the basicConfig format set by main() below.
    uvicorn.run(app, host=host, port=port, log_config=None)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    rbac.load()  # startup: read the role store, seed bootstrap admins once (add-rbac D4)
    # add-audit-log: start the age-only retention sweep (D6) — startup purge
    # plus every 24h, idempotent per process. The add-rbac storage sink is a
    # named follow-up (docs/authorization.md); its seam still logs events.
    audit.start_retention_sweep()
    serve()
