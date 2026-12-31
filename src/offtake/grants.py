"""Device grant store: durable grants + in-memory pending registrations (add-dev-proxy D1/D5).

Grants are records, not sessions — one JSON file mapping ``device_id`` to
``{device_id, public_key, subject, label, created_at, revoked}``, written
atomically (temp file + ``os.replace``) so a ``ui-api`` restart never logs
a device out and a failed write never corrupts the store. The threaded
server means every file mutation runs under one module lock.

Pending registrations live only in memory: an unguessable ``request_id``
gates one registration's status for ``PENDING_TTL_S`` seconds — approval
or denial is a single transition, and a lapsed one expires rather than
aging into a grant (design D1).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEVICES_FILE_ENV = "OFFTAKE_DEVICES_FILE"
DEFAULT_DEVICES_FILE = Path(".offtake/devices.json")

# D1: how long a pending registration can wait for a browser decision.
PENDING_TTL_S = 300

Json = dict[str, Any]

# One lock serializes every read-modify-write of the file (threaded server).
_lock = threading.RLock()
# Pending registrations are process-local by design: they must not survive
# a restart — an approval can only bind what the running process remembers.
_pending_lock = threading.RLock()
_PENDING: dict[str, Json] = {}


def devices_file() -> Path:
    """Durable store path (`OFFTAKE_DEVICES_FILE`, else the code default)."""
    raw = os.environ.get(DEVICES_FILE_ENV, "")
    return Path(raw) if raw else DEFAULT_DEVICES_FILE


def load() -> dict[str, Json]:
    """device_id → grant record; absent, unreadable, or corrupt file reads as empty."""
    path = devices_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("devices file unreadable at %s — starting from an empty store: %s", path, exc)
        return {}
    if not isinstance(raw, dict):
        log.warning("devices file malformed at %s — starting from an empty store", path)
        return {}
    return {str(device_id): record for device_id, record in raw.items() if isinstance(record, dict)}


def _write(records: dict[str, Json]) -> None:
    """Persist atomically: temp file beside the target, then ``os.replace``.

    Any OSError propagates (the caller surfaces it); the original file is
    untouched because ``os.replace`` either completes or raises.
    """
    path = devices_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(records, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)  # best effort: never mask the original failure
        raise


def put(record: Json) -> Json:
    """Upsert one grant and persist it (design D5); OSError propagates."""
    device_id = str(record["device_id"])
    with _lock:
        records = load()
        records[device_id] = {**record, "device_id": device_id}
        _write(records)
    return records[device_id]


def get(device_id: str) -> Json | None:
    """One grant record, revoked or not; None when unknown."""
    with _lock:
        return load().get(device_id)


def active(device_id: str) -> Json | None:
    """The grant a signature must verify against: present AND not revoked."""
    record = get(device_id)
    if record is None or record.get("revoked"):
        return None
    return record


def revoke(device_id: str) -> Json | None:
    """Mark a grant revoked (idempotent); None when unknown."""
    with _lock:
        records = load()
        record = records.get(device_id)
        if record is None:
            return None
        record = {**record, "revoked": True}
        records[device_id] = record
        _write(records)
        return record


# --- pending registrations (design D1): create → poll → decide, or lapse --


def _status(record: Json, now: float) -> str:
    """Derived on read: the decision if made, else expired past the TTL, else pending."""
    if record.get("decision"):
        return str(record["decision"])
    if now - float(record["created_epoch"]) > PENDING_TTL_S:
        return "expired"
    return "pending"


def _prune(now: float) -> None:
    """Drop records older than 2×TTL on each create, bounding memory.

    Everything past the TTL is decided-or-expired; 2× keeps a decided
    record around for one more TTL so a slow poll still learns the outcome.
    """
    for request_id, record in list(_PENDING.items()):
        if now - float(record["created_epoch"]) > 2 * PENDING_TTL_S:
            _PENDING.pop(request_id, None)


def pending_create(device_id: str, public_key: str, label: str) -> tuple[str, Json]:
    """One unguessable registration slot; returns (request_id, record)."""
    now = time.time()
    with _pending_lock:
        _prune(now)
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
        _PENDING[request_id] = record
        return request_id, dict(record)


def pending_get(request_id: str) -> Json | None:
    """The record with ``status`` computed fresh on every read, or None."""
    with _pending_lock:
        record = _PENDING.get(request_id)
        if record is None:
            return None
        snapshot = dict(record)
    return {**snapshot, "status": _status(snapshot, time.time())}


def pending_decide(request_id: str, decision: str, subject: str) -> Json | None:
    """Record one approve/deny under the session subject.

    Only a live, undecided, unexpired record accepts a decision — the race
    loser of a concurrent decide gets None and maps to 409 at the route.
    """
    now = time.time()
    with _pending_lock:
        record = _PENDING.get(request_id)
        if record is None or record.get("decision") is not None:
            return None
        if _status(record, now) != "pending":
            return None
        record = {**record, "decision": decision, "decided_epoch": now, "subject": subject}
        _PENDING[request_id] = record
        return dict(record)


def reset() -> None:
    """Clear every pending registration (test seam)."""
    with _pending_lock:
        _PENDING.clear()


def now_iso() -> str:
    """Grant ``created_at`` form: ISO-8601 UTC (design D5)."""
    return datetime.now(UTC).isoformat()
