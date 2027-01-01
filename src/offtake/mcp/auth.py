"""Transport-level authorization: identity borrowed, verdicts borrowed (D3).

Presence, validity, scope, and role are judged here — before any endpoint
contract runs — strictly through the machine-credential contract's own
validation seam (``CredentialStore.validate``) and roles resolved fresh
through :mod:`offtake.rbac` on every call. The facade stores no credential,
issues no token, and defines no role; every rejection is the uniform error
envelope surfaced as an MCP tool error.

The credential comes from the transport the session runs on: the HTTP
request's ``Authorization: Bearer`` header (streamable-HTTP), or the launch
environment's ``OFFTAKE_TOKEN`` (stdio — the same variable the CLI and CI
use for ui-api).
"""

from __future__ import annotations

import os

from fastmcp.server.dependencies import get_http_request

from .. import credentials, rbac
from ..cli_core import TOKEN_ENV
from .errors import deny

# v1 is read-only: the credential must carry the agent read scope (proposal),
# and the caller's freshly resolved role must hold the read permission the
# mapped endpoints declare — both borrowed, never re-derived here.
AGENT_SCOPE = "agent:read"
READ_PERMISSION = "read"


def _bearer() -> str | None:
    """This session's raw credential, before validation — header on HTTP, environment on stdio."""
    try:
        request = get_http_request()
    except RuntimeError:
        return os.environ.get(TOKEN_ENV, "").strip() or None
    raw = request.headers.get("authorization")
    if raw is None:
        return None
    scheme, sep, value = raw.partition(" ")
    if not sep or scheme.lower() != "bearer" or not value.strip():
        deny(401, "unauthorized", "authorization header is not a bearer credential")
    return value.strip()


def authorize(route: str) -> str:
    """Validate this call's bearer against the contracts, or deny with the uniform envelope.

    ``route`` labels the attempted endpoint (``GET /api/runs``) for the audit
    seam; computing it consults nothing. Returns the raw token on success so
    the caller can forward it to the endpoint contract.
    """
    token = _bearer()
    if token is None:
        deny(401, "unauthorized", "authentication required")
    entry = credentials.default_store().validate(token)
    if entry is None:
        deny(401, "unauthorized", "invalid, expired, or revoked bearer credential")
    subject = str(entry["subject"])
    scopes = frozenset(entry["scopes"])
    if AGENT_SCOPE not in scopes:
        _deny_scope(subject, route, f"credential scopes {sorted(scopes)} do not include {AGENT_SCOPE!r}")
    if READ_PERMISSION not in rbac.effective_permissions(rbac.Identity(subject)):
        _deny_scope(subject, route, _role_denial_message(subject))
    return token


def _role_denial_message(subject: str) -> str:
    role = rbac.role_of(subject)
    if role is None:
        return f"no role is assigned to subject {subject!r}"
    return f"subject {subject!r} with role {role!r} lacks the {READ_PERMISSION!r} permission"


def _deny_scope(subject: str, route: str, message: str) -> None:
    rbac.emit_auth_event(
        "authorization.denied",
        subject=subject,
        permission=READ_PERMISSION,
        route=route,
        decision="deny",
        actor_kind="machine",  # the principal is a credential, not a session
    )
    deny(403, "insufficient_scope", message)
