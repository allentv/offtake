"""The ordered authentication/authorization guard (adopt-fastapi-stack D2).

One function, same explicit branch sequence as the stdlib ``route_request``
had: bearer → device signature → session → permission. Wired app-level so it
runs for every matched route; the 404/405 exception handlers call it directly
so an unknown path still classifies through the guard first
(characterization rows ``undeclared-route-403`` / ``malformed-target-401``).
A present-but-failing credential NEVER falls through to the next branch —
that fall-through is the regression class the ordering exists to prevent.
"""

from __future__ import annotations

from fastapi import Request

from .. import auth, deviceauth, rbac
from .auth import (
    PUBLIC_PATHS,
    _authenticate_bearer,
    _authenticate_device,
    _require_permission,
    declared_permission,
)
from .payloads import ApiError
from .seams import identity_of, target_of


async def guard(request: Request) -> None:
    """Establish the request identity and enforce its permission, or raise the envelope.

    Re-entry safe: the 404/405 handlers run this after a matched route's
    dependency already ran it, and a second pass must not re-emit audit
    events or re-verify credentials.
    """
    if getattr(request.state, "guarded", False):
        return
    request.state.guarded = True
    path = request.url.path
    needs_session = path not in PUBLIC_PATHS and not path.startswith("/api/auth/")
    headers = request.headers
    identity = identity_of(request)
    # Bearer wins over any session cookie: when present the session below is
    # never consulted, and a failed validation never falls back to it (D2).
    # Exempt paths never consult the registry or the store; an explicit
    # identity= seam bypasses the branch entirely.
    auth_header = headers.get("Authorization") if identity is None and needs_session else None
    # Device signature: on a guarded route with no bearer, a present
    # X-Offtake-Device-Auth takes the request — verified before the session
    # lookup, so a bad signature raises 401 instead of falling to the cookie.
    device_token = (
        deviceauth._header(headers, deviceauth.DEVICE_AUTH_HEADER)
        if identity is None and needs_session and auth_header is None
        else None
    )
    if auth_header is None and identity is None and device_token is None:
        session = auth.session_from_cookie(headers.get("Cookie"))
        if session is not None:
            identity = rbac.Identity(subject=str(session["subject"]))
    machine = False
    try:
        if device_token is not None:
            # Verified against the ORIGINAL target: claims cover path+query.
            state = request.scope.get("state")
            if state is not None and "body" in state:
                body = state["body"]
            else:
                body = await request.body()
            identity = _authenticate_device(headers, request.method, target_of(request), body)
        if auth_header is not None:
            state = request.scope.get("state")
            store = state.get("credential_store") if state is not None else None
            identity = _authenticate_bearer(auth_header, request.method, path, store)
            machine = True
        # add-probe-readiness-access: a kubelet HTTP probe cannot
        # authenticate (its httpHeaders carry only literal strings), so an
        # unauthenticated GET /api/health/ready is admitted with no
        # identity — the handler then serves the probe's status-code
        # contract (200/503, overall status only). Only that exact shape
        # skips the checks: every credential branch above has already run
        # (a present-but-failing one raised before reaching here), and any
        # resolved identity still demands its permission as before.
        probe_open = path == "/api/health/ready" and request.method == "GET"
        if needs_session and identity is None and not probe_open:
            raise ApiError(401, "unauthorized", "authentication required")
        if needs_session and not machine and identity is not None:
            # needs_session excludes exactly the EXEMPT routes, so the
            # declared permission here is a real one or None (→ admin).
            # The machine path authorized above skips this: its delta scopes
            # are outside rbac.PERMISSIONS, so this check would deny them.
            required = declared_permission(request.method, path)
            _require_permission(
                identity, "admin" if required is None else required, f"{request.method} {path}"
            )
    finally:
        request.state.identity = identity
