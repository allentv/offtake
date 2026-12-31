"""Role and credential administration routes (add-rbac D6, add-machine-credentials D5)."""

from __future__ import annotations

from .. import audit, credentials, rbac
from .auth import _actor
from .payloads import ApiError, Json, _json_body


def _roles_list() -> tuple[int, Json]:
    """``GET /api/roles`` — every assignment (add-rbac D6; admin-gated by the guard)."""
    return 200, {"roles": [{"subject": subject, "role": role} for subject, role in rbac.assignments()]}


def _roles_put(subject: str, body: bytes | None, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``PUT /api/roles/{subject}`` — set a role; 400 unknown role, 409 last admin."""
    data = _json_body(body)
    role = data.get("role")
    if not isinstance(role, str):
        raise ApiError(400, "bad_request", "role is required")
    try:
        old = rbac.set_role(subject, role)
    except rbac.UnknownRole:
        raise ApiError(400, "bad_request", f"unknown role: {role!r}") from None
    except rbac.LastAdminConflict:
        raise ApiError(409, "conflict", f"cannot demote {subject!r}: it is the only admin") from None
    rbac.emit_auth_event("role.changed", actor=_actor(identity), target=subject, old=old, new=role)
    return 200, {"subject": subject, "role": role, "previous": old}


def _roles_delete(subject: str, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``DELETE /api/roles/{subject}`` — revoke; 409 when the last admin would go."""
    try:
        old = rbac.revoke_role(subject)
    except rbac.LastAdminConflict:
        raise ApiError(409, "conflict", f"cannot revoke {subject!r}: it is the only admin") from None
    if old is None:
        raise ApiError(404, "not_found", f"no role assigned to {subject!r}")
    rbac.emit_auth_event("role.changed", actor=_actor(identity), target=subject, old=old, new=None)
    return 200, {"subject": subject, "role": None, "previous": old}


def _credentials_list(store: credentials.CredentialStore) -> tuple[int, Json]:
    """``GET /api/credentials`` — metadata only; the store never exposes a hash or token."""
    return 200, {"credentials": store.list()}


def _credentials_issue(body: bytes | None, store: credentials.CredentialStore) -> tuple[int, Json]:
    """``POST /api/credentials`` — mint; the raw token is returned exactly once (D5)."""
    data = _json_body(body)
    name = data.get("name")
    scopes = data.get("scopes")
    subject = data.get("subject")
    if not isinstance(name, str) or not name:
        raise ApiError(400, "bad_request", "name is required")
    if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
        raise ApiError(400, "bad_request", "scopes must be a list of scope names")
    if subject is not None and (not isinstance(subject, str) or not subject):
        raise ApiError(400, "bad_request", "subject must be a non-empty string")
    try:
        # subject defaults to the credential name (D3): store.issue fills it in.
        metadata, token = store.issue(name, scopes, subject=subject)
    except credentials.UnknownScope as exc:
        raise ApiError(400, "bad_request", f"unknown scope: {exc.args[0]!r}") from None
    return 200, {"credential": metadata, "token": token}


def _credentials_revoke(credential_id: str, store: credentials.CredentialStore) -> tuple[int, Json]:
    """``POST /api/credentials/{id}/revoke`` — the token 401s from the next request on."""
    try:
        return 200, {"credential": store.revoke(credential_id)}
    except credentials.UnknownCredential:
        raise ApiError(404, "not_found", f"unknown credential: {credential_id!r}") from None


def _credentials_rotate(credential_id: str, store: credentials.CredentialStore) -> tuple[int, Json]:
    """``POST /api/credentials/{id}/rotate`` — same id/name/scopes, new secret, once (D5)."""
    try:
        metadata, token = store.rotate(credential_id)
    except credentials.UnknownCredential:
        raise ApiError(404, "not_found", f"unknown credential: {credential_id!r}") from None
    return 200, {"credential": metadata, "token": token}


def _audit_list(query: dict[str, list[str]]) -> tuple[int, Json]:
    """``GET /api/audit`` — filtered, keyset-paged trail (add-audit-log D5).

    Filters ``actor``/``action``/``since`` combine with AND; unknown query
    parameters are ignored. A malformed filter, cursor, or limit is a 400
    ``invalid_query`` in the uniform envelope — validation lives in
    ``audit.query`` so the store owns its own invariants.
    """
    try:
        events, next_cursor = audit.query(
            actor=query.get("actor", [None])[0],
            action=query.get("action", [None])[0],
            since=query.get("since", [None])[0],
            cursor=query.get("cursor", [None])[0],
            limit=query.get("limit", [None])[0],
        )
    except ValueError as exc:
        raise ApiError(400, "invalid_query", str(exc)) from None
    return 200, {"events": events, "next_cursor": next_cursor}
