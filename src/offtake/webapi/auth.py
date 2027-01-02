"""Auth handlers and the permission guard (add-login, add-rbac, add-dev-proxy, machine credentials)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, NoReturn

from .. import audit, auth, credentials, deviceauth, grants, metrics, rbac, workload
from .payloads import ApiError, CookiePayload, Json, _json_body

log = logging.getLogger(__name__)

def _session(cookie: str | None) -> tuple[int, Json]:
    """``GET /api/auth/session`` — identity seam (add-login D7) + live roles (add-rbac D8).

    Roles are read through the same accessor the guard uses: fresh on every
    call, never carried in the session itself.
    """
    session = auth.session_from_cookie(cookie)
    if session is None:
        raise ApiError(401, "unauthorized", "not authenticated")
    subject = str(session["subject"])
    role = rbac.role_of(subject)
    return 200, {"subject": session["subject"], "method": session["method"], "roles": [role] if role else []}


def _login(body: bytes | None, client: str | None) -> tuple[int, Json]:
    """``POST /api/auth/login`` — password sign-in (add-login D3).

    Errors stay deliberately generic (no account enumeration) and the
    failed-attempt limiter rejects a blocked key regardless of credentials.
    """
    data = _json_body(body)
    username = data.get("username")
    password = data.get("password")
    if not isinstance(username, str) or not isinstance(password, str) or not username:
        raise ApiError(400, "invalid_request", "username and password are required")
    retry_after = auth.throttle_retry_after(client, username)
    if retry_after is not None:
        metrics.inc("offtake_login_throttle_trips_total")
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    if not auth.verify_password(username, password):
        auth.record_failure(client, username)
        raise ApiError(401, "invalid_credentials", "authentication failed")
    auth.clear_failures(client, username)
    token = auth.create_session(username, "password")
    return 200, CookiePayload({"subject": username, "method": "password"}, auth.session_cookie(token))


def _logout(cookie: str | None) -> tuple[int, Json]:
    """``POST /api/auth/logout`` — revoke server-side state and cookie (D2)."""
    auth.destroy_session(cookie)
    return 200, CookiePayload({"ok": True}, auth.clear_cookie())


def _session_or_401(cookie: str | None) -> str:
    """The session subject, or the standard 401 (add-login seam).

    The ``/api/auth/*`` namespace is guard-exempt, so handlers below own
    their own session checks — approve/deny and the device routes all
    demand a live identity before touching any state.
    """
    session = auth.session_from_cookie(cookie)
    if session is None:
        raise ApiError(401, "unauthorized", "not authenticated")
    return str(session["subject"])


def _device_request_create(body: bytes | None, client: str | None) -> tuple[int, Json]:
    """``POST /api/auth/device-requests`` — open a pending registration (add-dev-proxy D1).

    Unauthenticated by design: the CLI has no session yet, so the endpoint
    validates itself and is throttled exactly like ``_login`` (the design
    risk note prices the exposure at the failed-attempt rate). Every
    rejection records a failure; a clean create clears the key.
    """
    retry_after = auth.throttle_retry_after(client, "device-request")
    if retry_after is not None:
        metrics.inc("offtake_login_throttle_trips_total")
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    try:
        data = _json_body(body)
    except ApiError:
        auth.record_failure(client, "device-request")
        raise
    device_id = data.get("device_id")
    public_key = data.get("public_key")
    label = data.get("label", "")
    if not isinstance(device_id, str) or not device_id:
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "device_id must be a non-empty string")
    if not isinstance(public_key, str) or not public_key:
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "public_key must be a PEM public key string")
    if not isinstance(label, str):
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "label must be a string")
    try:
        deviceauth.load_public_key(public_key)
    except ValueError:
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "public_key is not a valid PEM public key") from None
    auth.clear_failures(client, "device-request")
    request_id, _record = grants.pending_create(device_id, public_key, label)
    return 200, {
        "request_id": request_id,
        "approval_url": f"/devices/approve?request_id={request_id}",
        "device_id": device_id,
        "label": label,
        "fingerprint": deviceauth.fingerprint(public_key),
    }


def _device_request_poll(request_id: str) -> tuple[int, Json]:
    """``GET /api/auth/device-requests/{request_id}`` — status only (D1).

    The unguessable id gates exactly this registration: it reveals label,
    fingerprint, and (once approved) the bound subject — nothing else —
    and never grants data access.
    """
    record = grants.pending_get(request_id)
    if record is None:
        raise ApiError(404, "not_found", f"unknown device request: {request_id!r}")
    payload: Json = {
        "request_id": request_id,
        "status": record["status"],
        "device_id": record["device_id"],
        "label": record.get("label", ""),
        "fingerprint": deviceauth.fingerprint(str(record["public_key"])),
    }
    if record["status"] == "approved":
        payload["subject"] = record.get("subject")
    return 200, payload


def _device_decision(request_id: str, decision: str, cookie: str | None) -> tuple[int, Json]:
    """``POST /api/auth/device-requests/{id}/approve|deny`` — one session, one decision (D1).

    The session subject IS the grant's identity. Approve upserts — a repeat
    registration of the same device_id replaces its key and clears any
    revocation (re-login must restore access) — and emits ``device.grant``;
    deny (like expiry) creates no grant and emits nothing (the audit schema
    reserves only grant/revoke for devices).
    """
    subject = _session_or_401(cookie)
    record = grants.pending_get(request_id)
    if record is None:
        raise ApiError(404, "not_found", f"unknown device request: {request_id!r}")
    if record["status"] != "pending":
        raise ApiError(409, "already_decided", f"device request is already {record['status']}")
    decided = grants.pending_decide(request_id, decision, subject)
    if decided is None:
        # Lost a race with a concurrent decision between the read and here.
        raise ApiError(409, "already_decided", "device request is already decided")
    device_id = str(decided["device_id"])
    if decision != "approved":
        return 200, {"status": "denied", "device_id": device_id}
    label = str(decided.get("label", ""))
    grant: Json = {
        "device_id": device_id,
        "public_key": decided["public_key"],
        "subject": subject,
        "label": label,
        "created_at": grants.now_iso(),
        "revoked": False,
    }
    grants.put(grant)
    principal, actor_type = _audit_actor(rbac.Identity(subject))
    audit.emit(
        identity=principal,
        actor_type=actor_type,  # session principal → human (audit-event.v1 enum)
        action="device.grant",
        target=f"device:{device_id}",
        outcome="success",
        detail={"label": label},
    )
    return 200, {
        "status": "approved",
        "device_id": device_id,
        "label": label,
        "fingerprint": deviceauth.fingerprint(str(grant["public_key"])),
        "subject": subject,
    }


def _devices_list(cookie: str | None) -> tuple[int, Json]:
    """``GET /api/auth/devices`` — the session subject's own grants (D1).

    Revoked grants stay listed so a client can see why it was cut off.
    Ordering: created_at descending — the newest registration first.
    """
    subject = _session_or_401(cookie)
    devices = [record for record in grants.load().values() if record.get("subject") == subject]
    devices.sort(key=lambda record: str(record.get("created_at", "")), reverse=True)
    return 200, {"devices": devices}


def _devices_revoke(device_id: str, cookie: str | None) -> tuple[int, Json]:
    """``DELETE /api/auth/devices/{device_id}`` — idempotent kill switch (D5).

    Self-revoke is always allowed; revoking another subject's grant demands
    the ``admin`` permission, resolved fresh from the role store here (the
    auth namespace is guard-exempt, so this handler owns the check — the
    add-rbac seam, no role caching). One ``device.revoke`` audit event per
    actual transition, never for an already-revoked grant.
    """
    subject = _session_or_401(cookie)
    record = grants.get(device_id)
    if record is None:
        raise ApiError(404, "not_found", f"unknown device: {device_id!r}")
    owner = str(record.get("subject") or "")
    if owner != subject:
        _require_permission(rbac.Identity(subject), "admin", f"DELETE /api/auth/devices/{device_id}")
    was_revoked = bool(record.get("revoked"))
    grants.revoke(device_id)
    if not was_revoked:
        principal, actor_type = _audit_actor(rbac.Identity(subject))
        audit.emit(
            identity=principal,
            actor_type=actor_type,
            action="device.revoke",
            target=f"device:{device_id}",
            outcome="success",
            detail={"label": str(record.get("label", "")), "subject": owner},
        )
    return 200, {"device_id": device_id, "revoked": True}


def _actor(identity: rbac.Identity | None) -> str | None:
    return identity.subject if identity is not None else None


def _audit_actor(identity: rbac.Identity | None) -> tuple[str, str]:
    """Emission actor (add-audit-log spec): the request's authenticated
    principal, or ``system``/``control-plane`` while a deployment has no
    authentication layer."""
    if identity is None:
        return "control-plane", "system"
    return identity.subject, identity.kind


def _workload_token(
    body: bytes | None,
    client: str | None,
    store: credentials.CredentialStore,
    fetcher: Callable[[str], dict[str, Any]] | None,
) -> tuple[int, Json]:
    """``POST /api/auth/workload-token`` — OIDC workload exchange (add-machine-credentials D6).

    Lives in the auth-exempt namespace but validates itself, mirroring
    ``_login``: payload-independent throttle key first, failures recorded
    only on rejected exchanges (400s never count), one uniform 401 envelope
    for every validation failure.
    """
    data = _json_body(body)
    token = data.get("token")
    if not isinstance(token, str) or not token:
        raise ApiError(400, "invalid_request", "token is required")
    retry_after = auth.throttle_retry_after(client, "workload-token")
    if retry_after is not None:
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    try:
        metadata, raw = workload.exchange(token, store=store, fetch=fetcher)
    except workload.ExchangeError as exc:
        # Never log the token — only why the exchange failed.
        log.warning("workload token exchange rejected: %s", exc)
        auth.record_failure(client, "workload-token")
        raise ApiError(401, "unauthorized", "workload token exchange failed") from None
    auth.clear_failures(client, "workload-token")
    return 200, {"credential": metadata, "token": raw}


def _one_segment(value: object) -> bool:
    """A single safe path segment — the rejection ``find_run_snapshot`` applies, in one place.

    Applied to every run id, project, and environment that reaches the
    filesystem, so no URL-encoded separator or dot-segment can escape the
    mount (add-ci-runner-topology D2/D6).
    """
    return isinstance(value, str) and bool(value) and value not in (".", "..") and not any(
        char in value for char in "/\\\x00"
    )


# add-login D1: one enforcement point. Everything but health, the version
# pin, the auth routes themselves, and the HMAC-signed event ingress need
# no session (POST /api/events authenticates per-delivery in its handler,
# ci/events); the SPA turns a 401 into a /login redirect.
PUBLIC_PATHS = frozenset({"/api/health", "/api/version", "/api/openapi.json", "/api/docs", "/api/events"})

# add-rbac D1/D2: one authorization point, right after the 401 guard.
# EXEMPT is returned only for the public paths above (never reached by the
# guard — needs_session excludes exactly those); None means "undeclared"
# and defaults to admin at the guard — the fail-closed rule for future
# endpoints. Method mismatches on declared routes also read as None: the
# 405 from _route is then admin-only, which costs nothing (no side effect).
EXEMPT = "exempt"

_READ_PATHS = frozenset({"/api/jobs", "/api/freshness", "/api/lineage", "/api/catalog"})
_SETTINGS_PATHS = frozenset({"/api/environments", "/api/alerts/channels"})


def declared_permission(method: str, path: str) -> str | None:
    """Permission demanded by (method, path); EXEMPT for public routes; None = undeclared."""
    if path in PUBLIC_PATHS or path.startswith("/api/auth/"):
        return EXEMPT
    segments = [segment for segment in path.split("/") if segment]
    if segments[:2] == ["api", "roles"]:
        return "roles"
    if segments[:2] == ["api", "audit"]:
        # add-audit-log task 3.3: declared admin-class, not left to the
        # fail-closed default — the "admin" permission sits outside the
        # scopeable vocabulary, so no role below admin (and no machine
        # credential scope) can ever grant the trail.
        return "admin"
    if segments[:2] == ["api", "apply-requests"]:
        # add-prod-apply-approval: the pending list reads like run history
        # (viewer); the decisions are admin by spec — the guard resolves
        # the caller's roles fresh on every request (add-rbac seam).
        if method == "GET" and len(segments) == 2:
            return "read"
        if method == "POST" and len(segments) == 4:
            return "admin"
        return None
    if segments[:2] == ["api", "develop"] and method == "POST":
        return "run-dev"  # add-develop-preview routes (spec: developer)
    if segments[:2] == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
        return "run-dev" if method == "POST" else None
    if segments[:2] == ["api", "jobs"] and len(segments) == 3:
        # add-job-scaffold: both endpoints are side-effect-free (no repo
        # writes, no orchestrator calls), so they demand the same
        # permission as GET /api/jobs — viewers hold it. Method/path
        # mismatches fall through to the fail-closed default below.
        if segments[2] == "validate" and method == "POST":
            return "read"
        if segments[2] == "templates" and method == "GET":
            return "read"
    if segments[:2] == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
        return "run-dev" if method == "POST" else None
    # add-ci-runner-topology: pinned mapping — create is a trigger (run-dev),
    # status/topology/artifact reads are read, artifact writes are run-dev.
    if segments[:2] == ["api", "ci"]:
        if method == "POST" and segments[2:3] == ["runs"]:
            return "run-dev"
        if method == "GET" and (segments[2:3] == ["topology"] or (len(segments) == 4 and segments[2] == "runs")):
            return "read"
        return None
    if segments[:2] == ["api", "artifacts"]:
        if len(segments) == 5 and method == "GET":
            return "read"
        if len(segments) == 5 and method == "POST":
            return "run-dev"
        return None
    if method == "POST":
        return "settings" if path == "/api/alerts/test" else None
    if method != "GET":
        return None
    if segments[:2] == ["api", "runs"] or path in _READ_PATHS:
        return "read"
    if path in _SETTINGS_PATHS or path == "/api/alerts/test":
        return "settings"
    return None


def _denial_message(identity: rbac.Identity | None, required: str) -> str:
    if identity is None:
        return f"no authenticated identity holds {required!r}"
    role = rbac.role_of(identity.subject)
    if role is None:
        return f"no role is assigned to subject {identity.subject!r}"
    if identity.kind == "machine":
        return f"machine credential scopes for {identity.subject!r} do not grant {required!r}"
    return f"subject {identity.subject!r} with role {role!r} lacks the {required!r} permission"


def _require_permission(identity: rbac.Identity | None, required: str, route: str) -> None:
    """Raise the 403 envelope unless the identity holds ``required`` (add-rbac D1).

    The route guard and the apply refinement share this path so every
    denial emits its audit event (D7) and no denial can skip the seam.
    """
    if identity is not None and required in rbac.effective_permissions(identity):
        return
    rbac.emit_auth_event(
        "authorization.denied",
        subject=_actor(identity),
        permission=required,
        route=route,
        decision="deny",
    )
    raise ApiError(403, "forbidden", _denial_message(identity, required))


_credential_store_instance: credentials.CredentialStore | None = None


def _credential_store() -> credentials.CredentialStore:
    """The server's credential store (add-machine-credentials D1): one instance whose
    mtime check picks up CLI issuances without a restart; built on first use so tests
    that never send an Authorization header never touch the file."""
    global _credential_store_instance
    if _credential_store_instance is None:
        _credential_store_instance = credentials.default_store()
    return _credential_store_instance


def _deny_scope(subject: str, permission: str, route: str, message: str) -> NoReturn:
    """Audit-emit then raise the 403 ``insufficient_scope`` envelope (add-machine-credentials D4)."""
    rbac.emit_auth_event(
        "authorization.denied",
        subject=subject,
        permission=permission,
        route=route,
        decision="deny",
        actor_kind="machine",  # add-audit-log: the principal is a credential, not a session
    )
    raise ApiError(403, "insufficient_scope", message)


def _authenticate_bearer(
    auth_header: str,
    method: str,
    path: str,
    store: credentials.CredentialStore | None,
) -> rbac.Identity:
    """Validate ``Authorization: Bearer`` and authorize it for this route (design D1/D3/D4).

    Raises the 401 envelope for a non-bearer scheme or an invalid token, and the
    403 ``insufficient_scope`` envelope when the registry (D4) or the subject's
    freshly resolved role (D3) does not admit it — steps that ARE the bearer
    authorization decision, so the caller dispatches without ``_require_permission``
    (whose permission vocabulary would deny delta scopes like ``ci:run``).
    """
    scheme, sep, value = auth_header.partition(" ")
    if not sep or scheme.lower() != "bearer" or not value.strip():
        raise ApiError(401, "unauthorized", "authorization header is not a bearer credential")
    entry = (store if store is not None else _credential_store()).validate(value.strip())
    if entry is None:
        raise ApiError(401, "unauthorized", "invalid, expired, or revoked bearer credential")
    route = f"{method} {path}"
    subject = str(entry["subject"])
    required = declared_permission(method, path)
    permission = "admin" if required is None else required  # needs_session ⇒ never EXEMPT
    acceptable = credentials.acceptable_scopes(method, path)
    scopes = frozenset(entry["scopes"])
    if acceptable is None:
        _deny_scope(subject, permission, route, f"no bearer scope is registered for {route}")
    if not (scopes & acceptable):
        _deny_scope(
            subject,
            permission,
            route,
            f"credential scopes {sorted(scopes)} do not include any of {sorted(acceptable)} for {route}",
        )
    role_identity = rbac.Identity(subject)
    # `permission` is `required` for declared routes and the fail-closed admin
    # default for undeclared ones, so the role gate is identical either way —
    # an undeclared route that IS scope-mapped (the observability scrape reads)
    # still demands the admin role from the bearer's subject (D4). Role
    # reduction surfaces as insufficient_scope: the token stays valid (a 401
    # would claim otherwise); unmapped routes never reach this line.
    if permission not in rbac.effective_permissions(role_identity):
        rbac.emit_auth_event(
            "authorization.denied",
            subject=subject,
            permission=permission,
            route=route,
            decision="deny",
            actor_kind="machine",  # add-audit-log: bearer principal, not a session
        )
        raise ApiError(403, "insufficient_scope", _denial_message(role_identity, permission))
    return rbac.Identity(subject, kind="machine", scopes=tuple(entry["scopes"]))


def _authenticate_device(
    headers: Mapping[str, str], method: str, target: str, body: bytes | None
) -> rbac.Identity:
    """Verify ``X-Offtake-Device-Auth`` against the device's grant (add-dev-proxy D2/D6).

    Proof of possession, identity reference only: the grant resolves the
    subject; roles resolve fresh from the add-rbac seam on the guard's
    normal permission path below — nothing role-shaped is cached here or
    carried in the signature. Every failure raises the standard 401
    envelope, so a present signature never falls back to the session cookie.
    """
    device_id = deviceauth._header(headers, deviceauth.DEVICE_ID_HEADER)
    if not device_id:
        raise ApiError(401, "unauthorized", f"missing {deviceauth.DEVICE_ID_HEADER} header")
    grant = grants.active(device_id)
    if grant is None:
        # Unknown or revoked reads the same here; the CLI appends the
        # re-login instruction (add-dev-proxy D6 — its side of the seam).
        raise ApiError(401, "unauthorized", "device grant is unknown or revoked")
    try:
        deviceauth.verify_request(headers, method, target, body, str(grant["public_key"]))
    except deviceauth.DeviceAuthError as exc:
        raise ApiError(401, "unauthorized", str(exc)) from None
    return rbac.Identity(str(grant["subject"]))
