"""Control-plane JSON API (add-control-plane-ui; ported by adopt-fastapi-stack).

FastAPI serves the data behind the control-plane screens (uvicorn, one
worker — ``python -m offtake.webapi``), with declarative routing in the
``<family>_routes`` modules. :func:`route_request` remains the pure
in-process test seam — no socket — reimplemented over the ASGI app, and
every failure path still answers the JSON error envelope: 404/405 for
routes, 500 for job-spec failures, 502 for an unreachable or malformed
Airflow API behind the run-history proxy, 503 ``store_unavailable`` when
the configured artifact store cannot be reached (add-object-store-snapshots D2).
"""

from __future__ import annotations

from . import admin, reads, runs  # noqa: F401  — submodules re-exposed for the webapi.<module> test seams
from .app import get_app, iter_routes
from .auth import EXEMPT, PUBLIC_PATHS, declared_permission
from .ci import CI_HEARTBEAT_FRESH_S, CI_HEARTBEAT_INTERVAL_S
from .payloads import (
    PROJECT_DIR_ENV,
    ApiError,
    ArtifactPayload,
    CookiePayload,
    Json,
    RedirectPayload,
    _error,
    chip_for_state,
    default_jobs_file,
    step_status,
)
from .routes import route_request
from .server import main

__all__ = [
    "CI_HEARTBEAT_FRESH_S",
    "CI_HEARTBEAT_INTERVAL_S",
    "EXEMPT",
    "PROJECT_DIR_ENV",
    "PUBLIC_PATHS",
    "ApiError",
    "ArtifactPayload",
    "CookiePayload",
    "Json",
    "RedirectPayload",
    "_error",
    "chip_for_state",
    "declared_permission",
    "default_jobs_file",
    "get_app",
    "iter_routes",
    "main",
    "route_request",
    "step_status",
]
