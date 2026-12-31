"""Audit trail: event contract, append-only store, verification (add-audit-log).

``emit`` is the one emission seam every owning change calls (design D3):
keyword-only, validates against the committed schema
``schemas/audit-event.v1.json`` — an invalid event is logged and dropped, a
contract bug caught by tests, never a business failure — normalizes ``ts``
to fixed-precision UTC, chains the event (sha256 over ``prev_hash`` +
canonical JSON) and appends it to a local SQLite store behind
``OFFTAKE_AUDIT_DB``. It never raises: an audit outage must never mask or
reverse an outcome such as a triggered run or an established login (spec).

The store is INSERT-only — no code path updates or deletes an individual
row. Retention prunes by age only (``OFFTAKE_AUDIT_RETENTION_DAYS``, D6):
a read-side cutoff on every query plus a sweep at server startup and every
24h. ``verify`` walks the chain in ``seq`` order for tamper evidence (D7):
``[]`` = intact, problems = tampered/truncated, :class:`StoreUnavailable`
= missing or unreadable store — the CLI maps those to exit 0/1/2.
``query`` serves ``GET /api/audit``: keyset pagination on ``seq`` (newest
first) so pages stay stable under concurrent appends, AND-ed filters, and
the retention cutoff applied on every read.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

log = logging.getLogger(__name__)

Json = dict[str, Any]

DB_ENV = "OFFTAKE_AUDIT_DB"
RETENTION_ENV = "OFFTAKE_AUDIT_RETENTION_DAYS"
DEFAULT_DB = Path("volumes/audit/offtake-audit.db")
SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "audit-event.v1.json"

# Fixed-precision UTC: 6-digit microseconds so lexicographic order equals
# chronological order — what the `since` string comparison relies on (D4).
TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
GENESIS_HASH = "0" * 64

DEFAULT_LIMIT = 50
MIN_LIMIT = 1
MAX_LIMIT = 500

SWEEP_INTERVAL_S = 24 * 60 * 60

# One writer process, threaded server: every append serializes here (D4).
_WRITE_LOCK = threading.Lock()
_SWEEP_LOCK = threading.Lock()
_sweep_thread: threading.Thread | None = None
_warned_bad_retention = False


class StoreUnavailable(Exception):
    """The audit store is missing or cannot be opened/read (CLI exit 2)."""


def store_path() -> Path:
    """Store location: ``OFFTAKE_AUDIT_DB``, else the code default (D1)."""
    raw = os.environ.get(DB_ENV, "").strip()
    return Path(raw) if raw else DEFAULT_DB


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


def _canonical(value: Any) -> str:
    """Canonical JSON — deterministic bytes for both storage and the hash chain."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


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
        log.error("audit schema unavailable; dropped event %s -> %s: %s", action, target, exc)
        return
    if error is not None:
        # Contract bug (a test owns this path): log loudly, write nothing.
        log.error("invalid audit event dropped (%s -> %s): %s", action, target, error.message)
        return
    try:
        _append(event)
    except Exception as exc:  # noqa: BLE001 — D3: I/O failure logs, never raises
        log.error("audit event write failed (%s -> %s): %s", action, target, exc)


def _append(event: Json) -> None:
    """Chain and INSERT one event under the process-wide write lock (D4)."""
    path = store_path()
    with _WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS audit_events("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,"
                "ts TEXT NOT NULL, actor_identity TEXT NOT NULL, actor_type TEXT NOT NULL,"
                "action TEXT NOT NULL, target TEXT NOT NULL, outcome TEXT NOT NULL,"
                "detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL)"
            )
            row = conn.execute("SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = str(row[0]) if row else GENESIS_HASH
            hash_ = hashlib.sha256(f"{prev_hash}\n{_canonical(event)}".encode()).hexdigest()
            conn.execute(
                "INSERT INTO audit_events (id, ts, actor_identity, actor_type, action,"
                " target, outcome, detail, prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event["id"],
                    event["ts"],
                    event["actor"]["identity"],
                    event["actor"]["type"],
                    event["action"],
                    event["target"],
                    event["outcome"],
                    _canonical(event["detail"]),
                    prev_hash,
                    hash_,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def _open_read(path: Path) -> sqlite3.Connection:
    """Read-only open for readers: WAL needs a writable dir for -shm, so the
    read-only posture is enforced by ``PRAGMA query_only`` (no statement can
    write) rather than a ``mode=ro`` URI."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA query_only=ON")
    conn.row_factory = sqlite3.Row
    return conn


def _event_from_row(row: sqlite3.Row) -> Json:
    return {
        "v": 1,
        "id": row["id"],
        "ts": row["ts"],
        "actor": {"identity": row["actor_identity"], "type": row["actor_type"]},
        "action": row["action"],
        "target": row["target"],
        "outcome": row["outcome"],
        "detail": json.loads(row["detail"]),
    }


_SELECT = (
    "SELECT seq, id, ts, actor_identity, actor_type, action, target, outcome, detail,"
    " prev_hash, hash FROM audit_events"
)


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
    ``since``/``cursor``/``limit`` (the route maps that to 400).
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

    clauses: list[str] = []
    params: list[Any] = []
    days = retention_days()
    if days > 0:
        clauses.append("ts >= ?")
        params.append(_cutoff_ts(days))
    if actor is not None:
        clauses.append("actor_identity = ?")
        params.append(actor)
    if action is not None:
        clauses.append("action = ?")
        params.append(action)
    if since is not None:
        clauses.append("ts >= ?")
        params.append(_normalize_ts(since))
    if ceiling is not None:
        clauses.append("seq < ?")
        params.append(ceiling)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    # limit + 1 rows distinguish "another page exists" from "exhausted".
    params.append(page + 1)

    path = store_path()
    if not path.is_file():
        return [], None
    conn = _open_read(path)
    try:
        rows = conn.execute(f"{_SELECT}{where} ORDER BY seq DESC LIMIT ?", params).fetchall()
    finally:
        conn.close()
    events = [_event_from_row(row) for row in rows[:page]]
    next_cursor = str(rows[page - 1]["seq"]) if len(rows) > page else None
    return events, next_cursor


def sweep() -> int:
    """Delete events past the retention age — the only DELETE that exists (D6).

    Age predicate only: never by id, actor, or action. Returns the number
    of events removed (0 when retention is unset or the store is absent);
    I/O failure is logged, never raised (a sweep is housekeeping).
    """
    days = retention_days()
    if days <= 0:
        return 0
    path = store_path()
    if not path.is_file():
        return 0
    try:
        conn = sqlite3.connect(path)
        try:
            cursor = conn.execute("DELETE FROM audit_events WHERE ts < ?", (_cutoff_ts(days),))
            conn.commit()
            removed = cursor.rowcount or 0
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as exc:
        log.error("audit retention sweep failed: %s", exc)
        return 0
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
    the previous event's ``hash``, and the recomputed hash matching the
    stored one (an out-of-band edit changes the bytes). Trailing deletion
    is caught against ``sqlite_sequence`` (AUTOINCREMENT keeps the high-water
    mark the sequence ever reached). Once retention has pruned the head the
    oldest surviving event is the chain anchor — its ``prev_hash`` names the
    (deleted) predecessor, which is the price of age-based retention.

    Raises :class:`StoreUnavailable` when the store is missing or unreadable
    (CLI exit 2); returns the problem list when tampering is found (exit 1).
    """
    path = store_path()
    if not path.is_file():
        raise StoreUnavailable(f"audit store not found at {path} (set {DB_ENV})")
    problems: list[str] = []
    try:
        conn = _open_read(path)
        try:
            rows = conn.execute(f"{_SELECT} ORDER BY seq ASC").fetchall()
            high_water = conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name='audit_events'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise StoreUnavailable(f"audit store unreadable at {path}: {exc}") from None

    if not rows:
        if high_water is not None:
            problems.append(f"every event was deleted (sequence reached {high_water['seq']})")
        return 0, problems

    first = rows[0]
    running = GENESIS_HASH if first["seq"] == 1 else str(first["prev_hash"])
    if first["seq"] == 1 and first["prev_hash"] != GENESIS_HASH:
        problems.append("first event does not chain from the genesis hash")
    expected_seq = int(first["seq"])
    for row in rows:
        seq = int(row["seq"])
        if seq != expected_seq:
            problems.append(f"sequence gap: expected seq {expected_seq}, found {seq}")
        expected_seq = seq + 1
        if row["prev_hash"] != running:
            problems.append(f"hash chain broken at seq {seq}")
        try:
            event = _event_from_row(row)
        except (ValueError, TypeError) as exc:
            problems.append(f"unreadable detail at seq {seq}: {exc}")
            running = str(row["hash"])
            continue
        recomputed = hashlib.sha256(f"{row['prev_hash']}\n{_canonical(event)}".encode()).hexdigest()
        if recomputed != row["hash"]:
            problems.append(f"hash mismatch at seq {seq} (event {row['id']} was modified)")
        running = str(row["hash"])
    last_seq = int(rows[-1]["seq"])
    if high_water is None:
        problems.append(f"sequence high-water mark missing (last event is seq {last_seq})")
    elif last_seq != int(high_water["seq"]):
        problems.append(f"truncated trail: sequence reached {high_water['seq']}, last event is seq {last_seq}")
    return len(rows), problems

