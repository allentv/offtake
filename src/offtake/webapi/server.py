"""HTTP adapter: the programmatic uvicorn launcher and the ``main`` entry point.

adopt-fastapi-stack D5: one worker, sync handlers, port 8081 — the same
process model the stdlib ``ThreadingHTTPServer`` had, now serving the
FastAPI app directly. ``python -m offtake.webapi`` is unchanged.
"""

from __future__ import annotations

import logging
from pathlib import Path

import uvicorn

from .. import audit, control_plane_alerts, credentials, documents, grants, rbac
from ..artifacts import ArtifactStoreError, artifacts_root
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


def _migrate_legacy_stores() -> None:
    """One-shot boot copy-up (add-durable-control-plane-state D5).

    Each legacy local store is copied into the store root only while its
    key is absent — never overwriting store state, idempotent across
    restarts — and it runs *before* :func:`rbac.load` so migrated roles
    count as a non-empty store (bootstrap admins seed only into a truly
    empty one). An unreachable store logs loudly and defers: the process
    still boots and request-path reads fail closed with the ``503
    store_unavailable`` envelope (D6); the next restart retries copy-up.
    """
    for name, migrate in (
        ("roles", rbac.import_legacy),
        ("device grants", grants.import_legacy),
        ("credentials", credentials.import_legacy),
        ("audit trail", audit.bootstrap_legacy),
    ):
        try:
            migrate()
        except (ArtifactStoreError, OSError) as exc:
            log.error("legacy %s migration skipped (store unreachable): %s", name, exc)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    _migrate_legacy_stores()  # D5: legacy local stores → store root, once, before load()
    try:
        documents.verify_conditional_writes(artifacts_root())  # add-ha-control-plane D1
    except (ArtifactStoreError, OSError) as exc:
        # D6 boot posture: an outage defers the probe (request paths already
        # fail closed); an ignored conditional propagates and refuses to serve.
        log.error("conditional-write probe deferred (store unreachable): %s", exc)
    try:
        rbac.load()  # startup: read the role store, seed bootstrap admins once (add-rbac D4)
    except (ArtifactStoreError, OSError) as exc:
        # Boot must outlive a store outage (D6): the process still serves,
        # every store read fails closed as 503, and the next restart seeds.
        log.error("role store unreachable at boot — seeding deferred, requests fail closed: %s", exc)
    # add-audit-log: start the age-only retention sweep (D6) — startup purge
    # plus every 24h, idempotent per process. The add-rbac storage sink is a
    # named follow-up (docs/authorization.md); its seam still logs events.
    audit.start_retention_sweep()
    # add-control-plane-alert-delivery D6: the alert evaluator runs beside it
    # as an idempotent daemon thread; disabled (OFFTAKE_ALERTS_ENABLED=false)
    # starts nothing, and shutdown never joins it.
    control_plane_alerts.start()
    serve()
