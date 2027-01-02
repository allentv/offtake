"""Machine credentials: hashed store and fail-closed scope registry (add-machine-credentials).

Design D2/D6 — the store: an issued token is ``otk_<id>_<secret>``, and the
store document keeps only ``sha256(secret)``, so no listing, logging, or
later read can reveal a presentable credential. The location is
``control-plane/credentials.json`` under the store root, with
``OFFTAKE_CREDENTIALS_FILE`` as a full-location override (a path or an
``s3://`` URI). Every operation re-reads the document through the shared
helper — mtime-less by design, since an object-store location has no stat
and D6 accepts the read round trip — so an issuance by another process (the
``offtake credentials`` CLI) is picked up on the next call with no restart,
and an unreachable store raises instead of validating nothing quietly.
Validation is a dict lookup plus a constant-time ``hmac.compare_digest``;
revocation and rotation mutate the same entry, so both take effect on the
next ``validate`` in the same process.

Design D4 — the registry: :func:`acceptable_scopes` maps a protected route
to the bearer scopes that satisfy it. ``None`` (unmapped) fails closed —
the guard answers 403 ``insufficient_scope`` to every bearer credential,
so a peer change adding a route must register its scope instead of
inheriting silent access — while ``frozenset()`` marks mapped-but-
session-only routes no credential can ever satisfy. This module
deliberately duplicates the small route-path logic rather than importing
``webapi``: the guard imports *this* module, and importing back would
form a cycle.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import artifacts, documents

log = logging.getLogger(__name__)

STORE_ENV = "OFFTAKE_CREDENTIALS_FILE"
PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
STORE_KEY = "control-plane/credentials.json"
# The pre-store code default (D5): source of the one-shot boot copy-up.
LEGACY_CREDENTIALS_FILE = Path(".offtake") / "credentials.json"

# D4: the initial scope vocabulary — everything issuable today; only the
# scopes the registry below maps can open a route (artifacts:write opens
# exactly the artifact-write route the add-ci-runner-topology transport adds).
SCOPE_NAMES = frozenset({"ci:run", "artifacts:read", "artifacts:write", "agent:read", "agent:write"})

_TOKEN_PREFIX = "otk"

# Fields every stored entry carries; anything else on disk is ignored and
# an entry missing one of these validates as unknown (fail closed).
_ENTRY_FIELDS = frozenset(
    {"id", "name", "subject", "scopes", "token_hash", "created_at", "expires_at", "revoked_at", "last_used_at"}
)


class UnknownCredential(KeyError):
    """No entry with that credential id in the store."""


class UnknownScope(ValueError):
    """A scope name outside SCOPE_NAMES."""


def store_location() -> Path | str:
    """Full store location: ``$OFFTAKE_CREDENTIALS_FILE`` (a path or an
    ``s3://`` URI) wins outright; otherwise ``control-plane/credentials.json``
    under the store root (D1).

    Computed at call time (mirrors ``webapi.default_jobs_file``) so each
    CLI invocation sees the environment it was started with.
    """
    env = os.environ.get(STORE_ENV, "")
    if not env:
        return documents.location(artifacts.artifacts_root(), STORE_KEY)
    return env if artifacts.is_s3_uri(env) else Path(env)


def legacy_store_path() -> Path:
    """The old code default at call time: ``$OFFTAKE_PROJECT_DIR/.offtake/credentials.json``."""
    return Path(os.environ.get(PROJECT_DIR_ENV, ".")) / LEGACY_CREDENTIALS_FILE


def default_store() -> CredentialStore:
    """A store at :func:`store_location` — cheap to build; every operation re-reads the store."""
    return CredentialStore(store_location())


def import_legacy() -> bool:
    """One-shot boot copy-up (D5): the legacy local document into the store,
    only when the store key is absent — never overwriting, idempotent on a
    second call, and skipping (with a warning) a corrupt or unreadable
    legacy file so a bad volume can never crash boot or import garbage.
    Store failures propagate. Returns True when a copy-up happened.
    """
    root, key = _split_location(store_location())
    if documents.get(root, key) is not None:
        return False  # the store already speaks for itself
    legacy = legacy_store_path()
    try:
        document = json.loads(legacy.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        log.warning("legacy credential store unreadable at %s — skipping copy-up: %s", legacy, exc)
        return False
    if not isinstance(document, dict):
        log.warning("legacy credential store malformed at %s — skipping copy-up", legacy)
        return False
    documents.put(root, key, document)
    return True


def _split_location(location: Path | str) -> tuple[Path | str, str]:
    """Full document location → (store root, root-relative key) for ``documents.*``."""
    text = str(location)
    if artifacts.is_s3_uri(text):
        bucket, prefix = artifacts.s3_split(text)
        return f"s3://{bucket}", prefix
    path = Path(location)
    return path.parent, path.name


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _metadata(entry: dict[str, Any]) -> dict[str, Any]:
    """Public entry shape: every field except the hash, scope list copied."""
    meta = {key: value for key, value in entry.items() if key != "token_hash"}
    meta["scopes"] = list(entry["scopes"])
    return meta


# ``CredentialStore.list`` is part of the pinned API and shadows the builtin
# inside the class body, so its return type is named here where the builtin
# is still visible.
_MetadataList = list[dict[str, Any]]


class CredentialStore:
    """Store-backed credential store (design D2/D6).

    One instance addresses one full store location — a filesystem path or an
    ``s3://`` URI. Every public operation re-reads the document through the
    shared helper (mtime-less: an object-store location has no stat, and D6
    accepts the per-operation read), so another process's writes (the CLI's)
    land without a restart. ``clock`` is injected so expiry and
    ``last_used_at`` are deterministic in tests. A lock serializes the
    read-modify-write cycles the threaded server could otherwise interleave.
    """

    def __init__(self, path: Path | str, *, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}

    def issue(
        self,
        name: str,
        scopes: Iterable[str],
        *,
        subject: str | None = None,
        expires_at: float | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Mint a credential; returns ``(metadata, raw token)`` — the token is shown exactly once."""
        scope_names = list(scopes)
        for scope in scope_names:
            if scope not in SCOPE_NAMES:
                raise UnknownScope(scope)
        with self._lock:
            self._sync()
            cid = secrets.token_hex(6)
            while cid in self._entries:
                cid = secrets.token_hex(6)
            secret = secrets.token_urlsafe(32)
            now = self.clock()
            self._entries[cid] = {
                "id": cid,
                "name": name,
                "subject": name if subject is None else subject,
                "scopes": scope_names,
                "token_hash": _hash_secret(secret),
                "created_at": now,
                "expires_at": expires_at,
                "revoked_at": None,
                "last_used_at": now,
            }
            self._write()
            return _metadata(self._entries[cid]), f"{_TOKEN_PREFIX}_{cid}_{secret}"

    def list(self) -> _MetadataList:
        """Metadata for every credential (never a hash or token), oldest issue first."""
        with self._lock:
            self._sync()
            entries = sorted(self._entries.values(), key=lambda entry: (entry["created_at"], entry["id"]))
            return [_metadata(entry) for entry in entries]

    def revoke(self, credential_id: str) -> dict[str, Any]:
        """Mark a credential revoked; it validates as invalid from the next call on."""
        with self._lock:
            self._sync()
            entry = self._entries.get(credential_id)
            if entry is None:
                raise UnknownCredential(credential_id)
            if entry["revoked_at"] is None:
                entry["revoked_at"] = self.clock()
                self._write()
            return _metadata(entry)

    def rotate(self, credential_id: str) -> tuple[dict[str, Any], str]:
        """Replace the secret on the same credential (same id/name/scopes/subject); returns the new token once."""
        with self._lock:
            self._sync()
            entry = self._entries.get(credential_id)
            if entry is None:
                raise UnknownCredential(credential_id)
            secret = secrets.token_urlsafe(32)
            entry["token_hash"] = _hash_secret(secret)
            entry["revoked_at"] = None
            self._write()
            return _metadata(entry), f"{_TOKEN_PREFIX}_{credential_id}_{secret}"

    def validate(self, token: str) -> dict[str, Any] | None:
        """Entry metadata for a live token; ``None`` when malformed, unknown, revoked, or expired.

        A successful validation refreshes ``last_used_at``; persisting it
        is best-effort — a failed write on either backend is logged, never
        surfaced, so a bookkeeping problem cannot fail the request being
        authenticated.
        """
        parts = token.split("_", 2)
        if len(parts) != 3 or parts[0] != _TOKEN_PREFIX or not parts[1] or not parts[2]:
            return None
        _, cid, secret = parts
        with self._lock:
            self._sync()
            entry = self._entries.get(cid)
            if entry is None:
                return None
            expected = entry.get("token_hash")
            if not isinstance(expected, str) or not hmac.compare_digest(expected, _hash_secret(secret)):
                return None
            if entry["revoked_at"] is not None:
                return None
            now = self.clock()
            expires_at = entry["expires_at"]
            if expires_at is not None and expires_at <= now:
                return None
            entry["last_used_at"] = now
            try:
                self._write()
            except (OSError, artifacts.ArtifactStoreError) as exc:
                log.warning("could not persist last_used_at for credential %s: %s", cid, exc)
            return _metadata(entry)

    def _sync(self) -> None:
        """Re-read the store document — another process (the CLI) may have written (D2).

        Mtime-less by design: an ``s3://`` location has no stat, so every
        operation takes the read round trip (D6 rejects a TTL cache: it
        would buy a revocation-staleness window). Absent reads as empty;
        corrupt reads as empty after a warning (fail closed, like the role
        store); an unreachable store raises (D6 — never silently empty).
        """
        root, key = _split_location(self.path)
        try:
            document = documents.get(root, key)
        except documents.CorruptDocument as exc:
            log.warning("credential store corrupt at %s — treating as empty: %s", key, exc)
            self._entries = {}
            return
        if document is None:
            self._entries = {}
            return
        self._entries = {
            cid: entry
            for cid, entry in document.items()
            if isinstance(entry, dict) and _ENTRY_FIELDS <= entry.keys()
        }

    def _write(self) -> None:
        """Persist through the document helper: canonical bytes, atomic on both
        backends (D2), so the original document is untouched if the write fails."""
        root, key = _split_location(self.path)
        documents.put(root, key, dict(sorted(self._entries.items())))


# --- D4 scope registry -------------------------------------------------------

# What a bearer credential must hold: READ routes accept either read scope,
# TRIGGER routes either trigger scope, the artifact-write route its write
# scope (add-ci-runner-topology task 2.5 — pinned mapping).
_READ_SCOPES = frozenset({"artifacts:read", "agent:read"})
_TRIGGER_SCOPES = frozenset({"ci:run", "agent:write"})
_WRITE_SCOPES = frozenset({"artifacts:write"})
# Mapped but session-only: no bearer credential can ever satisfy these.
_SESSION_ONLY = frozenset()

# Duplicated from webapi on purpose (module docstring): public paths the
# guard skips before consulting the registry, and the literal route paths.
_EXEMPT_PATHS = frozenset({"/api/health", "/api/version"})
_READ_PATHS = frozenset({"/api/jobs", "/api/freshness", "/api/lineage", "/api/catalog"})
# add-audit-log: the admin-class trail read joins the roles/settings reads —
# mapped as session-only, so no bearer scope can ever satisfy it.
_SESSION_ONLY_GET_PATHS = frozenset({"/api/environments", "/api/alerts/channels", "/api/audit"})
# add-control-plane-observability D4: operator scrape/probe reads. The guard
# still demands admin (undeclared -> admin); this only lets a machine
# credential holding a read scope through the scope registry, so Prometheus
# can scrape with an Authorization: Bearer header.
_OBSERVABILITY_GET_PATHS = frozenset({"/api/metrics", "/api/health/ready"})


def acceptable_scopes(method: str, path: str) -> frozenset[str] | None:
    """Scopes that satisfy this route for a bearer credential (design D4).

    ``None`` = unmapped: the guard fails closed with 403
    ``insufficient_scope`` for every bearer credential, so a newly added
    route can never silently accept credentials. ``frozenset()`` = mapped
    but session-only — sessions pass, no credential scope ever will. The
    exempt public/auth paths also read ``None``; the guard never consults
    the registry for them.
    """
    if path in _EXEMPT_PATHS or path.startswith("/api/auth/"):
        return None
    segments = [segment for segment in path.split("/") if segment]
    family = segments[:2]
    if family == ["api", "roles"]:
        if method == "GET" and len(segments) == 2:
            return _SESSION_ONLY
        if method in ("PUT", "DELETE") and len(segments) == 3:
            return _SESSION_ONLY
        return None
    if family == ["api", "credentials"]:
        if method in ("GET", "POST") and len(segments) == 2:
            return _SESSION_ONLY
        if method == "POST" and len(segments) == 4 and segments[3] in ("revoke", "rotate"):
            return _SESSION_ONLY
        return None
    if family == ["api", "apply-requests"]:
        # add-prod-apply-approval: session-only governance — approvals are
        # human decisions, so no machine credential scope ever maps here
        # (unmapped shapes read None and fail closed).
        if method == "GET" and len(segments) == 2:
            return _SESSION_ONLY
        if method == "POST" and len(segments) == 4 and segments[3] in ("approve", "reject"):
            return _SESSION_ONLY
        return None
    if family == ["api", "ci"]:
        if method == "POST" and segments[2:3] == ["runs"]:
            return _TRIGGER_SCOPES
        if method == "GET" and (segments[2:3] == ["topology"] or (len(segments) == 4 and segments[2] == "runs")):
            return _READ_SCOPES
        return None
    if family == ["api", "artifacts"]:
        if len(segments) == 5 and method == "GET":
            return _READ_SCOPES
        if len(segments) == 5 and method == "POST":
            return _WRITE_SCOPES
        return None
    if method == "POST":
        if family == ["api", "develop"]:
            # add-develop-preview: the bounded develop loop is a run-dev
            # trigger — the same trigger vocabulary the job/run routes use.
            return _TRIGGER_SCOPES
        if family == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
            return _TRIGGER_SCOPES
        if family == ["api", "jobs"] and len(segments) == 3 and segments[2] == "validate":
            # add-job-scaffold: side-effect-free validation reads like GET /api/jobs.
            return _READ_SCOPES
        if family == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
            return _TRIGGER_SCOPES
        if path == "/api/alerts/test":
            return _SESSION_ONLY
        return None
    if method != "GET":
        return None
    if path in _READ_PATHS:
        return _READ_SCOPES
    if family == ["api", "jobs"] and len(segments) == 3 and segments[2] == "templates":
        # add-job-scaffold: the template presets are static data, a read.
        return _READ_SCOPES
    if path in _SESSION_ONLY_GET_PATHS:
        return _SESSION_ONLY
    if path in _OBSERVABILITY_GET_PATHS:
        return _READ_SCOPES
    if family == ["api", "runs"]:
        if len(segments) == 2 or len(segments) == 3:
            return _READ_SCOPES
        if len(segments) == 4 and segments[3] in ("results", "blast-radius"):
            return _READ_SCOPES
        if len(segments) == 5 and segments[3] in ("artifacts", "logs"):
            # add-run-log-pane: the live step-log read joins results and
            # artifacts — viewer (session) or a read scope (machine identity).
            return _READ_SCOPES
    return None
