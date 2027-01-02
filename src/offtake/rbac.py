"""Authorization: role store, permissions, identities, audit seam (add-rbac).

Role assignments are server-side state keyed by the authenticated subject
(design D3): one JSON document in the artifact store —
``control-plane/roles.json`` under the store root, with ``OFFTAKE_ROLES_FILE``
as a full-location override (path or ``s3://`` URI). Every authorization
decision reads the store fresh — never a startup-time memory copy — so a
role change lands on the identity's next request and an unreachable store
raises into the 503 ``store_unavailable`` envelope instead of answering an
empty map (add-durable-control-plane-state D6). Bootstrap seeds admins
exactly once — only into an empty store (D4). Authorization decisions and
role mutations publish in-process audit events (D7); persistence belongs to
``add-audit-log``.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import artifacts, documents

log = logging.getLogger(__name__)

ROLES_FILE_ENV = "OFFTAKE_ROLES_FILE"
BOOTSTRAP_ADMINS_ENV = "OFFTAKE_BOOTSTRAP_ADMINS"
ROLES_KEY = "control-plane/roles.json"
# The pre-store code default (D5): source of the one-shot boot copy-up.
LEGACY_ROLES_FILE = Path(".offtake/roles.json")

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


class _NoWrite(Exception):
    """A mutation decided there is nothing to write (absent subject).

    Raised inside ``documents.update``'s ``fn``; it propagates out
    unchanged — the loop never writes on this path (D6 parity).
    """


@dataclass(frozen=True)
class Identity:
    """Who is calling: a session subject (human) or a machine credential.

    ``kind``/``scopes`` are the seam ``add-machine-credentials`` fills in;
    a machine's effective permissions are role ∩ scopes (D5).
    """

    subject: str
    kind: str = "human"
    scopes: tuple[str, ...] = ()


def _split_location(location: Path | str) -> tuple[Path | str, str]:
    """Full document location → (store root, root-relative key) for ``documents.*``."""
    text = str(location)
    if artifacts.is_s3_uri(text):
        bucket, prefix = artifacts.s3_split(text)
        return f"s3://{bucket}", prefix
    path = Path(location)
    return path.parent, path.name


def roles_location() -> Path | str:
    """Full store location: ``OFFTAKE_ROLES_FILE`` (a path or an ``s3://`` URI)
    wins outright; otherwise ``control-plane/roles.json`` under the store root (D1)."""
    env = os.environ.get(ROLES_FILE_ENV, "")
    if not env:
        return documents.location(artifacts.artifacts_root(), ROLES_KEY)
    return env if artifacts.is_s3_uri(env) else Path(env)


def _read() -> dict[str, str]:
    """Fresh store → mapping. Absent or corrupt reads as empty (the corrupt
    policy: warn → empty → the next mutation repairs it); an unreachable
    store raises and callers let it propagate (D6 — never read as empty)."""
    root, key = _split_location(roles_location())
    try:
        document = documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("role store corrupt at %s — starting from an empty store: %s", key, exc)
        return {}
    if document is None:
        return {}
    return {subject: role for subject, role in document.items() if role in ROLE_NAMES}


def _valid(document: dict[str, Any] | None) -> dict[str, str]:
    """The mapping a mutation decides against: absent → empty, invalid stored
    values filtered (the read policy — so a mutation repairs the record)."""
    if document is None:
        return {}
    return {subject: role for subject, role in document.items() if role in ROLE_NAMES}


def _update_roles(fn: Callable[[dict[str, str]], dict[str, str]]) -> None:
    """Run one role mutation through D6's conditional-update loop.

    ``fn`` sees the current valid mapping and returns the replacement;
    a corrupt document decides against the empty mapping and the mutation
    repairs it (the read policy: warn → empty → next mutation repairs).
    Exceptions ``fn`` raises — ``LastAdminConflict``, ``_NoWrite`` — are
    decision outcomes and propagate out of ``documents.update`` unchanged.
    """
    root, key = _split_location(roles_location())
    try:
        # Generous but bounded: the process lock this loop replaces never
        # failed a caller, and each retry is one sub-millisecond read plus
        # one conditional write (the threaded single-replica parity pin).
        documents.update(root, key, lambda current: fn(_valid(current)), retries=20)
    except documents.CorruptDocument as exc:
        log.warning("role store corrupt at %s — the mutation repairs it: %s", key, exc)
        documents.put(root, key, fn({}))


def _bootstrap_subjects() -> list[str]:
    raw = os.environ.get(BOOTSTRAP_ADMINS_ENV, "")
    return [subject.strip() for subject in raw.split(",") if subject.strip()]


def load() -> dict[str, str]:
    """(Re)load from the store; seed `OFFTAKE_BOOTSTRAP_ADMINS` only when empty (D4).

    A non-empty store ignores the variable, so a revoked admin cannot
    reappear on restart. Called at server startup and by tests to simulate one.
    Seeding is create-if-absent (add-ha-control-plane 8.2): two replicas
    booting at once cannot clobber each other, nor a mutation that lands
    between the empty read and the write.
    """
    roles = _read()
    if not roles:
        seeded = {subject: "admin" for subject in _bootstrap_subjects()}
        if seeded:
            root, key = _split_location(roles_location())
            try:
                documents.create_if_absent(root, key, seeded)
                roles.update(seeded)
                log.info("seeded bootstrap admin(s) into empty role store: %s", sorted(seeded))
            except documents.AlreadyExists:
                roles = _read()  # a twin boot seeded first (or a mutation landed) — honor it
    return dict(roles)


def import_legacy() -> bool:
    """One-shot boot copy-up (D5): the legacy local document into the store,
    only when the store key is absent — never overwriting, idempotent on a
    second call, and skipping (with a warning) a corrupt or unreadable
    legacy file so a bad volume can never crash boot or import garbage.
    Store failures propagate. Returns True when a copy-up happened.
    """
    root, key = _split_location(roles_location())
    if documents.get(root, key) is not None:
        return False  # the store already speaks for itself
    try:
        document = json.loads(LEGACY_ROLES_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        log.warning("legacy role store unreadable at %s — skipping copy-up: %s", LEGACY_ROLES_FILE, exc)
        return False
    if not isinstance(document, dict):
        log.warning("legacy role store malformed at %s — skipping copy-up", LEGACY_ROLES_FILE)
        return False
    documents.put(root, key, document)
    return True


def role_of(subject: str) -> str | None:
    """Current role of a subject, read fresh from the store (never cached)."""
    return _read().get(subject)


def assignments() -> list[tuple[str, str]]:
    """Every (subject, role) pair, sorted by subject."""
    return sorted(_read().items())


def _admin_count(roles: dict[str, str]) -> int:
    return sum(1 for role in roles.values() if role == "admin")


def set_role(subject: str, role: str) -> str | None:
    """Assign/replace a subject's role; returns the previous role.

    Raises UnknownRole for a name outside ROLE_NAMES and LastAdminConflict
    when the change would remove the last admin (D6). The check and the
    write ride ``documents.update``'s conditional loop, so both run against
    the value persisted now — a concurrent change re-decides, never
    overwrites from a stale snapshot (add-ha-control-plane D6).
    """
    if role not in ROLE_NAMES:
        raise UnknownRole(role)
    previous: str | None = None

    def mutate(roles: dict[str, str]) -> dict[str, str]:
        nonlocal previous
        previous = roles.get(subject)
        if previous == "admin" and role != "admin" and _admin_count(roles) <= 1:
            raise LastAdminConflict(subject)
        roles[subject] = role
        return dict(sorted(roles.items()))

    _update_roles(mutate)
    return previous


def revoke_role(subject: str) -> str | None:
    """Remove a subject's assignment; returns the previous role, None when
    the subject held none (no write). LastAdminConflict guards the last
    admin, checked inside the conditional-update loop (add-ha-control-plane
    D6) so every process refuses — on the value persisted now.
    """
    previous: str | None = None

    def mutate(roles: dict[str, str]) -> dict[str, str]:
        nonlocal previous
        previous = roles.get(subject)
        if previous is None:
            raise _NoWrite
        if previous == "admin" and _admin_count(roles) <= 1:
            raise LastAdminConflict(subject)
        del roles[subject]
        return dict(sorted(roles.items()))

    try:
        _update_roles(mutate)
    except _NoWrite:
        return None
    return previous


def effective_permissions(identity: Identity | None) -> frozenset[str]:
    """Permissions this identity holds right now (design D5).

    Humans get their role's permissions. Machines get those permissions
    intersected with the credential's scopes — unknown scope values grant
    nothing, and no scopes means no permissions.
    """
    if identity is None:
        return frozenset()
    base = ROLE_PERMISSIONS.get(_read().get(identity.subject, ""), frozenset())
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