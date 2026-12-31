"""Request seams: test/transport-injected state resolved per request (adopt-fastapi-stack D8).

The stdlib ``route_request`` took its seams as keyword arguments
(``jobs_file``, ``mount``, ``identity``, ``store``, ``workload_fetcher``).
The FastAPI port carries the same values in the ASGI scope's ``state``
dict — the in-process facade writes them, the real server path finds none
and falls back to the environment defaults exactly like before.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import Request

from .. import artifacts, rbac
from ..snapshot import ARTIFACTS_MOUNT
from .payloads import default_jobs_file

__all__ = [
    "client_of",
    "default_jobs_file",
    "identity_of",
    "mount_of",
    "principal",
    "raw_body",
    "seam",
    "store_root_of",
    "target_of",
]


def seam(request: Request, name: str) -> Any:
    """One injected seam value; ``None`` when the transport injected nothing.

    The in-process facade always writes every seam key into the scope
    state, so it wins outright. The real server path injects nothing
    there and falls back to app-level state (``app.state.jobs_file`` set
    at startup — the ``ControlPlaneServer`` jobs_file of old), then to
    the environment defaults inside the handlers.
    """
    state = request.scope.get("state")
    if state is not None and name in state:
        return state[name]
    return getattr(request.app.state, name, None)


def mount_of(request: Request) -> Any:
    """The snapshot/lineage mount (an injected mount IS the store root)."""
    mount = seam(request, "mount")
    return ARTIFACTS_MOUNT if mount is None else mount


def store_root_of(request: Request) -> str:
    """Store-root resolution (add-object-store-snapshots D2): injected mount,
    else ``$OFFTAKE_ARTIFACTS_ROOT``, else the bind-mount default."""
    mount = seam(request, "mount")
    if mount is not None:
        return str(mount)
    return os.environ.get(artifacts.ARTIFACTS_ROOT_ENV) or str(ARTIFACTS_MOUNT)


def identity_of(request: Request) -> rbac.Identity | None:
    """The ``identity=`` test seam: a pre-built principal skips the auth branches."""
    return seam(request, "forced_identity")


def principal(request: Request) -> rbac.Identity | None:
    """The identity the guard established (session subject, device, or bearer)."""
    return getattr(request.state, "identity", None)


def target_of(request: Request) -> str:
    """The original request-target (path + query), as device signatures cover it."""
    raw = seam(request, "raw_target")
    if raw is not None:
        return raw
    query = request.url.query
    return request.url.path + (f"?{query}" if query else "")


def client_of(request: Request) -> str | None:
    return request.client.host if request.client else None


async def raw_body(request: Request) -> bytes | None:
    """The raw request body, ``None`` when absent — the ``body=`` seam.

    Body bytes are cached on the request, so the guard reading them first
    (device signature verification) and the handler reading them after both
    see the identical value.
    """
    body = await request.body()
    return body or None
