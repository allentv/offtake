"""Device grant store: durable grants + pending registrations (add-dev-proxy D1/D5).

Grants are records, not sessions — one JSON document in the artifact store
mapping ``device_id`` to ``{device_id, public_key, subject, label,
created_at, revoked}`` at ``control-plane/devices.json`` under the store
root (``OFFTAKE_DEVICES_FILE`` overrides with a full location: a path or an
``s3://`` URI). Every read goes through the shared document helper, so a
``ui-api`` restart never logs a device out, a failed write never corrupts
the store, and an unreachable store raises instead of reading as empty
(add-durable-control-plane-state D6). Every mutation rides
``documents.update()``'s read-conditional-write loop, so a concurrent
write from another control-plane process is never overwritten by a stale
read (add-ha-control-plane D6) — no module lock guards anything.

Pending registrations are TTL-bound store records beside the grant
document, at ``control-plane/device-requests/<request_id>.json`` under
the same store location (add-ha-control-plane D2): an unguessable
``request_id`` gates one registration's status for ``PENDING_TTL_S``
seconds, pollable and decidable from any process sharing the store; the
decide step runs through ``documents.update()``, so a concurrent decide
yields exactly one winner (the loser maps to 409 at the route); and a
lapsed record expires rather than aging into a grant (design D1).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import artifacts, documents

log = logging.getLogger(__name__)

DEVICES_FILE_ENV = "OFFTAKE_DEVICES_FILE"
DEVICES_KEY = "control-plane/devices.json"
# The pre-store code default (D5): source of the one-shot boot copy-up.
LEGACY_DEVICES_FILE = Path(".offtake/devices.json")
# Pending registrations live beside the grant document (D2), under this
# directory name, wherever the grant store's location puts it.
PENDING_DIRNAME = "device-requests"

# D1: how long a pending registration can wait for a browser decision.
PENDING_TTL_S = 300

Json = dict[str, Any]


class _Refused(Exception):
    """The pending record cannot accept this decision — absent, already
    decided, or expired. Raised from inside ``documents.update()`` (whose
    fn exceptions propagate unchanged) and mapped to None, which the route
    turns into 409 exactly as before."""


class _UnknownGrant(Exception):
    """``revoke`` found no record for the device — maps to None."""


def _split_location(location: Path | str) -> tuple[Path | str, str]:
    """Full document location → (store root, root-relative key) for ``documents.*``."""
    text = str(location)
    if artifacts.is_s3_uri(text):
        bucket, prefix = artifacts.s3_split(text)
        return f"s3://{bucket}", prefix
    path = Path(location)
    return path.parent, path.name


def devices_location() -> Path | str:
    """Full store location: ``OFFTAKE_DEVICES_FILE`` (a path or an ``s3://``
    URI) wins outright; otherwise ``control-plane/devices.json`` under the
    store root (D1)."""
    env = os.environ.get(DEVICES_FILE_ENV, "")
    if not env:
        return documents.location(artifacts.artifacts_root(), DEVICES_KEY)
    return env if artifacts.is_s3_uri(env) else Path(env)


def load() -> dict[str, Json]:
    """device_id → grant record; absent or corrupt reads as empty (the
    corrupt policy: warn → empty → the next mutation repairs it); an
    unreachable store raises (D6 — never read as empty)."""
    root, key = _split_location(devices_location())
    try:
        document = documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("device store corrupt at %s — starting from an empty store: %s", key, exc)
        return {}
    if document is None:
        return {}
    return {device_id: record for device_id, record in document.items() if isinstance(record, dict)}


def import_legacy() -> bool:
    """One-shot boot copy-up (D5): the legacy local document into the store,
    only when the store key is absent — never overwriting, idempotent on a
    second call, and skipping (with a warning) a corrupt or unreadable
    legacy file so a bad volume can never crash boot or import garbage.
    Store failures propagate. Returns True when a copy-up happened.
    """
    root, key = _split_location(devices_location())
    if documents.get(root, key) is not None:
        return False  # the store already speaks for itself
    try:
        document = json.loads(LEGACY_DEVICES_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        log.warning("legacy device store unreadable at %s — skipping copy-up: %s", LEGACY_DEVICES_FILE, exc)
        return False
    if not isinstance(document, dict):
        log.warning("legacy device store malformed at %s — skipping copy-up", LEGACY_DEVICES_FILE)
        return False
    documents.put(root, key, document)
    return True


def put(record: Json) -> Json:
    """Upsert one grant through the conditional-write loop (design D6):
    the upsert runs on the record as it is *now* in the store, so a
    concurrent revoke or put in another process is never lost to a stale
    read. Store failures (``OSError`` / ``ArtifactStoreError``) propagate.
    """
    device_id = str(record["device_id"])
    stored: Json = {**record, "device_id": device_id}
    root, key = _split_location(devices_location())

    def _upsert(current: dict[str, Any] | None) -> dict[str, Any]:
        records: dict[str, Json] = (
            {} if current is None else {k: v for k, v in current.items() if isinstance(v, dict)}
        )
        records[device_id] = stored
        return records

    try:
        written = documents.update(root, key, _upsert)
    except documents.CorruptDocument as exc:
        # Corrupt policy (as load() warns): start from empty and repair the
        # key with this write — the same outcome the pre-loop code had.
        log.warning("device store corrupt at %s — starting from an empty store: %s", key, exc)
        documents.put(root, key, {device_id: stored})
        return stored
    return written[device_id]


def get(device_id: str) -> Json | None:
    """One grant record, revoked or not; None when unknown."""
    return load().get(device_id)


def active(device_id: str) -> Json | None:
    """The grant a signature must verify against: present AND not revoked."""
    record = get(device_id)
    if record is None or record.get("revoked"):
        return None
    return record


def revoke(device_id: str) -> Json | None:
    """Mark a grant revoked (idempotent); None when unknown.

    The existence and idempotence checks run *inside* the update loop
    (design D6): a concurrent write in another process is re-read before
    this one lands, so a revoke can never be based on — or overwritten
    by — a stale store state.
    """
    root, key = _split_location(devices_location())

    def _revoke(current: dict[str, Any] | None) -> dict[str, Any]:
        if current is None:
            raise _UnknownGrant
        record = current.get(device_id)
        if not isinstance(record, dict):
            raise _UnknownGrant
        return {**current, device_id: {**record, "revoked": True}}

    try:
        written = documents.update(root, key, _revoke)
    except _UnknownGrant:
        return None
    except documents.CorruptDocument:
        return None  # corrupt reads as empty (load's policy): the grant is unknown
    return written[device_id]


# --- pending registrations (design D1): create → poll → decide, or lapse ----


def _status(record: Json, now: float) -> str:
    """Derived on read: the decision if made, else expired past the TTL, else pending."""
    if record.get("decision"):
        return str(record["decision"])
    if now - float(record["created_epoch"]) > PENDING_TTL_S:
        return "expired"
    return "pending"


def _pending_prefix(devices_key: str) -> str:
    """The pending directory beside the grant document (``<dir>/device-requests``)."""
    parent = devices_key.rsplit("/", 1)[0] if "/" in devices_key else ""
    return f"{parent}/{PENDING_DIRNAME}" if parent else PENDING_DIRNAME


def _pending_location(request_id: str) -> tuple[Path | str, str] | None:
    """(store root, record key) for one pending registration; None for an
    unsafe id — rejected rather than escaped, exactly like approvals."""
    if not request_id or request_id in (".", "..") or any(c in request_id for c in "/\\\x00"):
        return None
    root, devices_key = _split_location(devices_location())
    return root, f"{_pending_prefix(devices_key)}/{request_id}.json"


def _pending_read(root: Path | str, key: str) -> Json | None:
    """The record at ``key``; None when absent or corrupt (warn → miss)."""
    try:
        return documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("pending device registration unreadable at %s: %s", key, exc)
        return None


def _prune(root: Path | str, prefix: str, now: float) -> None:
    """Drop records older than 2×TTL on each create, bounding storage.

    Everything past the TTL is decided-or-expired; 2× keeps a decided
    record around for one more TTL so a slow poll still learns the outcome.
    """
    for key in documents.list_keys(root, prefix):
        record = _pending_read(root, key)
        if record is None or now - float(record["created_epoch"]) > 2 * PENDING_TTL_S:
            documents.delete(root, key)


def pending_create(device_id: str, public_key: str, label: str) -> tuple[str, Json]:
    """One unguessable registration slot; returns (request_id, record)."""
    now = time.time()
    root, devices_key = _split_location(devices_location())
    prefix = _pending_prefix(devices_key)
    _prune(root, prefix, now)
    while True:
        request_id = secrets.token_urlsafe(32)
        record: Json = {
            "request_id": request_id,
            "device_id": device_id,
            "public_key": public_key,
            "label": label,
            "created_epoch": now,  # internal clock; grants store ISO-8601 instead
            "decision": None,
            "decided_epoch": None,
            "subject": None,
        }
        try:
            documents.create_if_absent(root, f"{prefix}/{request_id}.json", record)
        except documents.AlreadyExists:
            continue  # token collision (vanishingly rare): draw another slot
        return request_id, dict(record)


def pending_get(request_id: str) -> Json | None:
    """The record with ``status`` computed fresh on every read, or None."""
    location = _pending_location(request_id)
    if location is None:
        return None
    record = _pending_read(*location)
    if record is None:
        return None
    return {**record, "status": _status(record, time.time())}


def pending_decide(request_id: str, decision: str, subject: str) -> Json | None:
    """Record one approve/deny under the session subject.

    Only a live, undecided, unexpired record accepts a decision — the
    check and the write ride ``documents.update()``, so of two concurrent
    decides (in one process or two) exactly one wins; every refusal —
    unknown id, already decided, expired — returns None, which the route
    maps to 409 (or 404 on a pre-read miss) as before.
    """
    location = _pending_location(request_id)
    if location is None:
        return None
    root, key = location
    now = time.time()

    def _decide(current: Json | None) -> Json:
        if current is None or current.get("decision") is not None:
            raise _Refused
        if _status(current, now) != "pending":
            raise _Refused
        return {**current, "decision": decision, "decided_epoch": now, "subject": subject}

    try:
        return documents.update(root, key, _decide)
    except _Refused:
        return None
    except documents.CorruptDocument as exc:
        log.warning("pending device registration unreadable at %s: %s", key, exc)
        return None


def reset() -> None:
    """Clear every pending registration (test seam)."""
    root, devices_key = _split_location(devices_location())
    for key in documents.list_keys(root, _pending_prefix(devices_key)):
        documents.delete(root, key)


def now_iso() -> str:
    """Grant ``created_at`` form: ISO-8601 UTC (design D5)."""
    return datetime.now(UTC).isoformat()
