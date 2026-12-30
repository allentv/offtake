"""Authorization: role store, permissions, identities, audit seam (add-rbac).

Role assignments are server-side state keyed by the authenticated subject
(design D3): a JSON file is the durable copy, a lock-guarded in-memory dict
is the authoritative one, read fresh on every request so a role change
takes effect on the identity's next request. Bootstrap seeds admins exactly
once — only into an empty store (D4). Authorization decisions and role
mutations publish in-process audit events (D7); persistence belongs to
``add-audit-log``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ROLES_FILE_ENV = "OFFTAKE_ROLES_FILE"
BOOTSTRAP_ADMINS_ENV = "OFFTAKE_BOOTSTRAP_ADMINS"
DEFAULT_ROLES_FILE = Path(".offtake/roles.json")

# The permission vocabulary (design D5): machine scopes are drawn from
# exactly this set, and a scope value outside it grants nothing.
PERMISSIONS = frozenset({"read", "run-dev", "prod-apply", "credentials", "settings", "event-ingress", "roles"})

ROLE_NAMES = ("viewer", "developer", "admin")

# Cumulative roles (admin ⊇ developer ⊇ viewer): one subject, one role.
# The admin role additionally holds the "admin" permission — what the guard
# demands for routes with no declared permission (the fail-closed default).
# It is deliberately outside PERMISSIONS, the scopeable vocabulary, so no
# machine credential scope can ever grant it.
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "developer": frozenset({"read", "run-dev"}),
    "admin": PERMISSIONS | {"admin"},
}


class UnknownRole(ValueError):
    """A role name outside ROLE_NAMES."""


class LastAdminConflict(Exception):
    """An operation that would leave the deployment with no admin (D6)."""


@dataclass(frozen=True)
class Identity:
    """Who is calling: a session subject (human) or a machine credential.

    ``kind``/``scopes`` are the seam ``add-machine-credentials`` fills in;
    a machine's effective permissions are role ∩ scopes (D5).
    """

    subject: str
    kind: str = "human"
    scopes: tuple[str, ...] = ()


def roles_file() -> Path:
    """The durable store path (`OFFTAKE_ROLES_FILE`, else the code default)."""
    env = os.environ.get(ROLES_FILE_ENV, "")
    return Path(env) if env else DEFAULT_ROLES_FILE


def _read_disk() -> dict[str, str]:
    """File → mapping. Absent, unreadable, or corrupt reads as empty (fail closed)."""
    path = roles_file()
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("roles file unreadable at %s — starting from an empty store: %s", path, exc)
        return {}
    if not isinstance(raw, dict):
        log.warning("roles file malformed at %s — starting from an empty store", path)
        return {}
    return {str(subject): role for subject, role in raw.items() if role in ROLE_NAMES}


def _write_disk(roles: dict[str, str]) -> None:
    path = roles_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(sorted(roles.items())), indent=2) + "\n")


def _bootstrap_subjects() -> list[str]:
    raw = os.environ.get(BOOTSTRAP_ADMINS_ENV, "")
    return [subject.strip() for subject in raw.split(",") if subject.strip()]


def load() -> dict[str, str]:
    """(Re)load from disk; seed `OFFTAKE_BOOTSTRAP_ADMINS` only when empty (D4).

    A non-empty store ignores the variable, so a revoked admin cannot
    reappear on restart. Called at server startup and by tests to simulate one.
    """
    with _lock:
        roles = _read_disk()
        if not roles:
            seeded = {subject: "admin" for subject in _bootstrap_subjects()}
            if seeded:
                roles.update(seeded)
                _write_disk(roles)
                log.info("seeded bootstrap admin(s) into empty role store: %s", sorted(seeded))
        _roles.clear()
        _roles.update(roles)
        return dict(roles)


_lock = threading.RLock()
_roles: dict[str, str] = {}  # authoritative copy (D3); empty until load()


def role_of(subject: str) -> str | None:
    """Current role of a subject, resolved fresh (never cached per session)."""
    with _lock:
        return _roles.get(subject)


def assignments() -> list[tuple[str, str]]:
    """Every (subject, role) pair, sorted by subject."""
    with _lock:
        return sorted(_roles.items())


def _admin_count() -> int:
    return sum(1 for role in _roles.values() if role == "admin")


def set_role(subject: str, role: str) -> str | None:
    """Assign/replace a subject's role; returns the previous role.

    Raises UnknownRole for a name outside ROLE_NAMES and LastAdminConflict
    when the change would remove the last admin (D6). Write-through on success.
    """
    if role not in ROLE_NAMES:
        raise UnknownRole(role)
    with _lock:
        old = _roles.get(subject)
        if old == "admin" and role != "admin" and _admin_count() <= 1:
            raise LastAdminConflict(subject)
        _roles[subject] = role
        _write_disk(_roles)
        return old


def revoke_role(subject: str) -> str | None:
    """Remove a subject's assignment; returns the previous role, None when
    the subject held none (no write). LastAdminConflict guards the last admin.
    """
    with _lock:
        old = _roles.get(subject)
        if old is None:
            return None
        if old == "admin" and _admin_count() <= 1:
            raise LastAdminConflict(subject)
        del _roles[subject]
        _write_disk(_roles)
        return old


def effective_permissions(identity: Identity | None) -> frozenset[str]:
    """Permissions this identity holds right now (design D5).

    Humans get their role's permissions. Machines get those permissions
    intersected with the credential's scopes — unknown scope values grant
    nothing, and no scopes means no permissions.
    """
    if identity is None:
        return frozenset()
    with _lock:
        base = ROLE_PERMISSIONS.get(_roles.get(identity.subject, ""), frozenset())
    if identity.kind != "machine":
        return base
    granted = frozenset(scope for scope in identity.scopes if scope in PERMISSIONS)
    return base & granted


# --- audit emit seam (design D7): emission only, no storage ----------------

AuthSink = Callable[[dict[str, Any]], None]
_SINKS: list[AuthSink] = []


def register_auth_sink(sink: AuthSink) -> None:
    """Register a consumer (``add-audit-log`` registers the persistent one)."""
    _SINKS.append(sink)


def emit_auth_event(kind: str, **fields: Any) -> None:
    """Publish one authorization event to the logger and every registered sink."""
    event = {"kind": kind, **fields}
    log.info("auth event: %s", event)
    for sink in tuple(_SINKS):
        try:
            sink(dict(event))
        except Exception as exc:  # noqa: BLE001 — a failing sink must never fail the request
            log.warning("auth event sink failed: %s", exc)