"""Audit trail: event contract, append-only store, verification (add-audit-log).

``emit`` is the one emission seam every owning change calls (design D3):
keyword-only, validates against the committed schema
``schemas/audit-event.v1.json`` — an invalid event is logged and dropped, a
contract bug caught by tests, never a business failure — normalizes ``ts``
to fixed-precision UTC, chains the event (sha256 over ``prev_hash`` +
canonical JSON) and persists it as one JSON object in the audit store
behind ``OFFTAKE_AUDIT_DB`` (see :mod:`offtake.audit_store`: a directory
path or ``s3://`` URI override, an existing regular file there is the
legacy SQLite migration source, otherwise ``<root>/control-plane/audit/``).
It never raises: an audit outage must never mask or reverse an outcome
such as a triggered run or an established login (spec).

The store is INSERT-only — no code path updates or deletes an individual
event; retention prunes by age only (``OFFTAKE_AUDIT_RETENTION_DAYS``, D6):
a read-side cutoff on every query plus a sweep at server startup and every
24h, never lowering the ``head.json`` high-water mark. ``verify`` walks
the chain in ``seq`` order for tamper evidence (D7): ``[]`` = intact,
problems = tampered/truncated, :class:`StoreUnavailable` = missing or
unreadable store — the CLI maps those to exit 0/1/2. ``query`` serves
``GET /api/audit``: newest-first keyset pagination on ``seq`` (the
``limit+1`` next-page trick) so pages stay stable under concurrent
appends, AND-ed filters, and the retention cutoff applied on every read —
a list-and-scan over the retention-bounded object set (D4).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from . import artifacts, documents, metrics
from .audit_store import (
    DB_ENV,
    GENESIS_HASH,
    Json,
    append_event,
    bootstrap_legacy,  # noqa: F401 — re-export: the boot migration seam is audit.bootstrap_legacy
    canonical_json,
    list_events,
    read_head,
    store_location,
)

log = logging.getLogger(__name__)

RETENTION_ENV = "OFFTAKE_AUDIT_RETENTION_DAYS"
SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "audit-event.v1.json"

# Fixed-precision UTC: 6-digit microseconds so lexicographic order equals
# chronological order — what the `since` string comparison relies on (D4).
TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

EVENT_FIELDS = ("v", "id", "ts", "actor", "action", "target", "outcome", "detail")

DEFAULT_LIMIT = 50
MIN_LIMIT = 1
MAX_LIMIT = 500

SWEEP_INTERVAL_S = 24 * 60 * 60

_SWEEP_LOCK = threading.Lock()
_sweep_thread: threading.Thread | None = None
_warned_bad_retention = False


class StoreUnavailable(Exception):
    """The audit store is missing or cannot be read (CLI exit 2)."""


def retention_days() -> int:
    """Configured retention age in days; 0 = keep indefinitely (D6).

    An unparseable value keeps everything (never silently delete) and warns
    once, so a typo fails safe rather than pruning the trail.
    """
    global _warned_bad_retention
    raw = os.environ.get(RETENTION_ENV, "").strip()
    if not raw:
        return 0
    try:
        days = int(raw)
    except ValueError:
        if not _warned_bad_retention:
            log.warning("invalid %s=%r: keeping audit events indefinitely", RETENTION_ENV, raw)
            _warned_bad_retention = True
        return 0
    return max(days, 0)


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def _now_ts() -> str:
    return datetime.now(UTC).strftime(TS_FORMAT)


def _normalize_ts(raw: str) -> str:
    """RFC 3339 input → the fixed-precision comparison form; ValueError otherwise."""
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"since must be an RFC 3339 timestamp: {raw!r}") from None
    if parsed.tzinfo is None:
        raise ValueError(f"since must carry a UTC offset: {raw!r}")
    return parsed.astimezone(UTC).strftime(TS_FORMAT)


def _cutoff_ts(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime(TS_FORMAT)


def _event_of(document: Any) -> Json | None:
    """The eight event fields of a stored object; None when the record is
    not a well-formed audit event (corrupt or out-of-band edited — each
    caller owns how it reports that)."""
    if not isinstance(document, dict):
        return None
    if any(field not in document for field in EVENT_FIELDS):
        return None
    if not isinstance(document.get("seq"), int):
        return None
    if not isinstance(document.get("prev_hash"), str) or not isinstance(document.get("hash"), str):
        return None
    actor = document.get("actor")
    if not isinstance(actor, dict) or not isinstance(actor.get("identity"), str):
        return None
    if not isinstance(document.get("ts"), str):
        return None
    return {field: document[field] for field in EVENT_FIELDS}


def emit(
    *,
    identity: str,
    actor_type: str,
    action: str,
    target: str,
    outcome: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append one audit event; never raises on validation or I/O failure (D3).

    Call sites are the mutation handlers themselves, invoked before the
    response is built. Validation failure or an unwritable store logs an
    error naming the failed emission and returns — the originating request
    completes with its normal response (spec: audit failures never block
    the business action).
    """
    event: Json = {
        "v": 1,
        "id": str(uuid.uuid4()),
        "ts": _now_ts(),
        "actor": {"identity": identity, "type": actor_type},
        "action": action,
        "target": target,
        "outcome": outcome,
        "detail": detail if detail is not None else {},
    }
    try:
        error = next(_validator().iter_errors(event), None)
    except Exception as exc:  # noqa: BLE001 — D3: an audit outage never masks an outcome
        metrics.inc("offtake_audit_write_failures_total")
        log.error("audit schema unavailable; dropped event %s -> %s: %s", action, target, exc)
        return
    if error is not None:
        # Contract bug (a test owns this path): log loudly, write nothing.
        log.error("invalid audit event dropped (%s -> %s): %s", action, target, error.message)
        return
    try:
        append_event(event)
    except Exception as exc:  # noqa: BLE001 — D3: I/O failure logs, never raises
        metrics.inc("offtake_audit_write_failures_total")
        log.error("audit event write failed (%s -> %s): %s", action, target, exc)


def query(
    *,
    actor: str | None = None,
    action: str | None = None,
    since: str | None = None,
    cursor: str | None = None,
    limit: int | str | None = None,
) -> tuple[list[Json], str | None]:
    """Filtered, newest-first page for ``GET /api/audit`` (D5).

    Filters AND together; unknown/absent filters are no-ops. ``since`` is
    normalized to the fixed-precision UTC form before comparison.
    ``cursor`` is the opaque continuation (the ``seq`` ceiling from the
    previous page) — new appends take positions above every cursor, so
    pages never repeat or skip pre-existing events. Returns
    ``(events, next_cursor)`` with ``next_cursor`` null exactly when the
    result is exhausted. Raises ``ValueError`` for a malformed
    ``since``/``cursor``/``limit`` (the route maps that to 400); an
    unreachable store raises (the app maps that to 503). A corrupt event
    object is logged and skipped — ``verify`` owns its reporting.
    """
    if limit is None:
        page = DEFAULT_LIMIT
    else:
        try:
            page = int(limit)
        except (TypeError, ValueError):
            raise ValueError(f"limit must be an integer between {MIN_LIMIT} and {MAX_LIMIT}") from None
        if not MIN_LIMIT <= page <= MAX_LIMIT:
            raise ValueError(f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}")
    ceiling: int | None = None
    if cursor is not None:
        try:
            ceiling = int(cursor)
        except (TypeError, ValueError):
            raise ValueError("cursor must be an opaque continuation from next_cursor") from None
        if ceiling < 1:
            raise ValueError("cursor must be an opaque continuation from next_cursor")
    since_ts = _normalize_ts(since) if since is not None else None
    days = retention_days()
    cutoff = _cutoff_ts(days) if days > 0 else None

    location = store_location()
    matched: list[Json] = []
    matched_seqs: list[int] = []
    # Newest first: the entries are sorted by parsed seq, so walk reversed.
    for seq, key in reversed(list_events(location)):
        if ceiling is not None and seq >= ceiling:
            continue
        try:
            document = documents.get(location, key)
        except documents.CorruptDocument:
            log.warning("audit: skipping corrupt event object %s", key)
            continue
        event = _event_of(document)
        if event is None:
            log.warning("audit: skipping malformed event object %s", key)
            continue
        if cutoff is not None and event["ts"] < cutoff:
            continue
        if actor is not None and event["actor"]["identity"] != actor:
            continue
        if action is not None and event["action"] != action:
            continue
        if since_ts is not None and event["ts"] < since_ts:
            continue
        matched.append(event)
        matched_seqs.append(seq)
        if len(matched) > page:
            break  # limit + 1 matches distinguish "another page" from "exhausted"
    events = matched[:page]
    # The cursor is the seq ceiling = the last returned event's seq, so the
    # continuation (`seq < cursor`) starts exactly after this page.
    next_cursor = str(matched_seqs[page - 1]) if len(matched) > page else None
    return events, next_cursor


def sweep() -> int:
    """Delete events past the retention age — the only DELETE that exists (D6).

    Age predicate only: never by id, actor, or action, and never the
    ``head.json`` high-water mark (retention must not mask truncation).
    An event whose age is unknown (corrupt record) is kept. Returns the
    number of events removed (0 when retention is unset or the store is
    absent); I/O failure is logged, never raised (a sweep is housekeeping).
    """
    days = retention_days()
    if days <= 0:
        return 0
    location = store_location()
    cutoff = _cutoff_ts(days)
    removed = 0
    try:
        for _seq, key in list_events(location):
            try:
                document = documents.get(location, key)
            except documents.CorruptDocument:
                continue  # age unknown → keep; verify reports the record
            if not isinstance(document, dict):
                continue
            ts = document.get("ts")
            if not isinstance(ts, str) or ts >= cutoff:
                continue
            if documents.delete(location, key):
                removed += 1
    except (OSError, artifacts.ArtifactStoreError) as exc:
        log.error("audit retention sweep failed: %s", exc)
        return removed
    if removed:
        log.info("audit retention swept %d event(s) older than %d day(s)", removed, days)
    return removed


def start_retention_sweep(interval_s: float = SWEEP_INTERVAL_S) -> None:
    """Sweep now (startup), then every ``interval_s`` — daemon thread (D6).

    Idempotent per process: a live sweep thread is never duplicated.
    """
    global _sweep_thread
    with _SWEEP_LOCK:
        if _sweep_thread is not None and _sweep_thread.is_alive():
            return
        sweep()

        def _loop() -> None:
            while True:
                time.sleep(interval_s)
                sweep()

        _sweep_thread = threading.Thread(target=_loop, name="audit-retention", daemon=True)
        _sweep_thread.start()


def verify() -> tuple[int, list[str]]:
    """Walk the chain in ``seq`` order; ``(events_checked, problems)`` (D7).

    Checks per event: contiguous sequence positions, ``prev_hash`` linking
    the previous event's ``hash``, and the recomputed hash (over the
    canonical event as stored) matching the stored one — an out-of-band
    edit changes the bytes. Trailing deletion is caught against
    ``head.json`` (the high-water mark of every seq ever allocated;
    retention never lowers it). Once retention has pruned the head the
    oldest surviving event is the chain anchor — its ``prev_hash`` names
    the (deleted) predecessor, which is the price of age-based retention.

    Raises :class:`StoreUnavailable` when the store is missing or unreadable
    (CLI exit 2); returns the problem list when tampering is found (exit 1).
    """
    location = store_location()
    try:
        entries = list_events(location)
    except (OSError, artifacts.ArtifactStoreError) as exc:
        raise StoreUnavailable(f"audit store unreadable at {location}: {exc}") from None
    head_corrupt = False
    try:
        head_record = read_head(location)
    except documents.CorruptDocument:
        head_record, head_corrupt = None, True  # present but not JSON: tamper evidence
    if not entries and head_record is None and not head_corrupt:
        raise StoreUnavailable(f"audit store not found at {location} (set {DB_ENV})")

    problems: list[str] = []
    head_seq = head_record.get("seq") if isinstance(head_record, dict) else None
    if not isinstance(head_seq, int):
        head_seq = None
        if head_corrupt or head_record is not None:
            problems.append("sequence high-water mark unreadable")
    if not entries:
        if head_seq is not None:
            problems.append(f"every event was deleted (sequence reached {head_seq})")
        return 0, problems

    running: str | None = None
    anchor_done = False
    expected_seq = entries[0][0]
    for seq, key in entries:
        if seq != expected_seq:
            problems.append(f"sequence gap: expected seq {expected_seq}, found {seq}")
        expected_seq = seq + 1
        try:
            document = documents.get(location, key)
        except (OSError, artifacts.ArtifactStoreError) as exc:
            raise StoreUnavailable(f"audit store unreadable at {location}: {exc}") from None
        except documents.CorruptDocument as exc:
            problems.append(f"unreadable event at seq {seq}: {exc}")
            running, anchor_done = None, True
            continue
        event = _event_of(document)
        if not isinstance(document, dict):
            problems.append(f"unreadable event at seq {seq}: missing record")
            running, anchor_done = None, True
            continue
        if event is None:
            problems.append(f"unreadable event at seq {seq}: malformed record")
            running, anchor_done = None, True
            continue
        if document["seq"] != seq:
            problems.append(f"sequence position mismatch: key says {seq}, record says {document['seq']}")
        if seq == 1 and document["prev_hash"] != GENESIS_HASH:
            problems.append("first event does not chain from the genesis hash")
        if not anchor_done:
            anchor_done = True
            running = GENESIS_HASH if seq == 1 else str(document["prev_hash"])
        if running is not None and document["prev_hash"] != running:
            problems.append(f"hash chain broken at seq {seq}")
        recomputed = hashlib.sha256(
            f"{document['prev_hash']}\n{canonical_json(event)}".encode()
        ).hexdigest()
        if recomputed != document["hash"]:
            problems.append(f"hash mismatch at seq {seq} (event {document['id']} was modified)")
        running = str(document["hash"])

    last_seq = entries[-1][0]
    if head_seq is None:
        if not head_corrupt and head_record is None:
            problems.append(f"sequence high-water mark missing (last event is seq {last_seq})")
        # a present-but-unreadable mark was already reported above
    elif last_seq < head_seq:
        problems.append(
            f"truncated trail: sequence reached {head_seq}, last event is seq {last_seq}"
        )
    elif last_seq > head_seq:
        problems.append(
            f"high-water mark behind the trail (reached {head_seq}, last event is seq {last_seq})"
        )
    return len(entries), problems
