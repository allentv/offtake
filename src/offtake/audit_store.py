"""Audit object store: one JSON object per event (add-ha-control-plane D4).

The chain is data, not a database. Every event lives at its own key inside
the audit directory — ``<zero-padded seq>.json``, the position itself, so
two processes can allocate disjoint positions with a conditional create
alone (no lock, no counter document to drift) — as one canonical JSON
object carrying ``seq``, ``ts``, ``prev_hash`` and ``hash`` exactly as the
retired SQLite rows did, so listing in seq order walks the chain and
``verify`` reads sequentially as before. The predecessor layout from
add-durable-control-plane-state (``<seq>-<uuid>.json``) stays fully
readable: seq parsing accepts both, so an upgraded store's trail verifies
and extends as if written by one process. ``head.json`` persists the
high-water mark ``AUTOINCREMENT`` used to keep: the last sequence ever
allocated, advanced by a monotonic conditional update after each winning
append and never lowered (retention deletes event objects only), which is
what makes truncation detectable without a database — verification
evidence only; allocation reads the listing, never the mark.

Location (design D5): ``OFFTAKE_AUDIT_DB`` when set — a directory path or
an ``s3://`` URI is an explicit override for the object directory; an
existing regular FILE at that path is the legacy SQLite store, the
migration source for :func:`bootstrap_legacy`, not the object directory.
Absent an override the location derives from the store root at
``control-plane/audit/``.

Store failures follow the shared contract (D6): an absent key is a clean
miss, an unreachable store raises :class:`artifacts.ArtifactStoreError`
or ``OSError`` — never a silent empty result.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from . import artifacts, documents

Json = dict[str, Any]

DB_ENV = "OFFTAKE_AUDIT_DB"
LEGACY_DB = Path("volumes/audit/offtake-audit.db")  # the pre-object-store default (migration source)
AUDIT_PREFIX = "control-plane/audit"
HEAD_KEY = "head.json"
GENESIS_HASH = "0" * 64
SEQ_WIDTH = 12

# Both event layouts — the position-keyed ``<digits>.json`` and the legacy
# ``<digits>-<uuid>.json``; ``head.json`` and anything else is not an event.
EVENT_KEY_RE = re.compile(r"^(\d+)(?:-[0-9a-fA-F-]+)?\.json$")

log = logging.getLogger(__name__)


def canonical_json(value: Any) -> str:
    """Canonical JSON — deterministic bytes for both storage and the hash chain."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


# --- location resolution (D5) -------------------------------------------------


def store_location() -> Path | str:
    """The audit object directory: ``OFFTAKE_AUDIT_DB`` override, else root-derived.

    The override's shape: a directory path or ``s3://`` URI names the
    object directory outright; an existing regular FILE there is the
    legacy SQLite store (``bootstrap_legacy``'s source), and the location
    then falls back to the store root. Unset → ``<root>/control-plane/audit/``
    under ``$OFFTAKE_ARTIFACTS_ROOT`` (D1).
    """
    raw = os.environ.get(DB_ENV, "").strip()
    if raw:
        if artifacts.is_s3_uri(raw):
            return raw
        path = Path(raw)
        if not path.is_file():
            return path
        # An existing regular file is the legacy SQLite store (migration
        # source), not the object directory: fall through to the root.
    return documents.location(artifacts.artifacts_root(), AUDIT_PREFIX)


def legacy_db_path() -> Path:
    """Where the legacy SQLite trail lives: the override when it names an
    existing file, else the old code default."""
    raw = os.environ.get(DB_ENV, "").strip()
    if raw and Path(raw).is_file():
        return Path(raw)
    return LEGACY_DB


# --- keys and listings --------------------------------------------------------


def position_key(seq: int) -> str:
    """``<zero-padded seq>.json`` — the position IS the key (D4), so a
    conditional create allocates it; lexicographic order equals seq order."""
    return f"{seq:0{SEQ_WIDTH}d}.json"


def parse_event_key(key: str) -> int | None:
    """The seq encoded in an event key, either layout; None for anything else
    (``head.json``)."""
    match = EVENT_KEY_RE.fullmatch(key)
    return int(match.group(1)) if match else None


def list_events(location: Path | str) -> list[tuple[int, str]]:
    """``(seq, key)`` for every event object, sorted by parsed seq — never by
    raw key, so correctness never depends on the padding. Store failures raise."""
    entries: list[tuple[int, str]] = []
    for key in documents.list_keys(location):
        seq = parse_event_key(key)
        if seq is not None:
            entries.append((seq, key))
    entries.sort()
    return entries


def read_head(location: Path | str) -> Json | None:
    """``head.json`` — the high-water mark record; None when absent.

    :class:`documents.CorruptDocument` propagates: present-but-garbled is a
    tamper-evidence signal, each caller owns its policy.
    """
    return documents.get(location, HEAD_KEY)


# --- append -------------------------------------------------------------------


# Position-allocation attempts before the append surfaces as a write failure.
APPEND_ATTEMPTS = 5


def append_event(event: Json) -> int:
    """Chain and persist one event at a conditionally created position (D4).

    Allocation reads only the listing: candidate position = max existing
    ``seq`` + 1, ``prev_hash`` = the chain hash of the event at that max
    (an event at ``n+1`` can only exist after ``n``, so the predecessor is
    observed before it is referenced), then ``create_if_absent`` on the
    position-keyed name — the key is the position, so of two racing writers
    exactly one wins it; the loser re-lists and retries. No counter
    document is read or written for allocation, so nothing can drift: every
    winner writes exactly its own position and the trail stays contiguous.

    After the event lands, the head mark advances through a monotonic
    conditional update (verify's high-water evidence, never allocation
    input), so a concurrent winner can never lower it — and a crash in
    between leaves a head behind the trail, which ``verify`` reports and
    the next append repairs, rather than a head that hides a lost write.
    Exhausting the retry budget raises; the emission seam maps that to its
    write-failure contract (D3).
    """
    location = store_location()
    for _attempt in range(APPEND_ATTEMPTS):
        entries = list_events(location)
        seq = entries[-1][0] + 1 if entries else 1

        prev_hash = GENESIS_HASH
        if entries:
            tail = documents.get(location, entries[-1][1])
            if tail is not None and isinstance(tail.get("hash"), str):
                prev_hash = tail["hash"]
            # A vanished tail (an all-old sweep racing this append) starts a
            # fresh chain from genesis, exactly as an emptied SQLite store did.

        hash_ = hashlib.sha256(f"{prev_hash}\n{canonical_json(event)}".encode()).hexdigest()
        document = {**event, "seq": seq, "prev_hash": prev_hash, "hash": hash_}
        try:
            documents.create_if_absent(location, position_key(seq), document)
        except documents.AlreadyExists:
            continue  # another process won this position — allocate again
        _advance_head(location, seq)
        return seq
    raise documents.UpdateConflict(f"audit: no free position after {APPEND_ATTEMPTS} attempts")


def _advance_head(location: Path | str, seq: int) -> None:
    """Raise ``head.json`` to at least ``seq`` — monotonic, never allocation input.

    The D1 update loop max-merges the mark, so concurrent winners serialize
    on the precondition and the true high-water survives for ``verify``. A
    corrupt mark is overwritten with the winning position (recovery, as the
    append always did); ``verify`` reports the tamper either way.
    """
    def _raise(current: Json | None) -> Json:
        observed = current.get("seq") if isinstance(current, dict) else None
        return {"seq": max(seq, observed) if isinstance(observed, int) else seq}

    try:
        documents.update(location, HEAD_KEY, _raise)
    except documents.CorruptDocument:
        log.warning("audit head mark unreadable at %s; recovering from events", location)
        documents.put(location, HEAD_KEY, {"seq": seq})


# --- legacy migration (D5) ----------------------------------------------------


def _legacy_documents(legacy: Path) -> list[tuple[int, Json]]:
    """Rebuild stored objects from the legacy SQLite rows, byte-exact.

    The legacy hashes were computed over the canonical event alone, which
    is exactly what :func:`audit.verify` still recomputes — so the chain
    survives the migration unchanged. Raises on a corrupt store or row.
    """
    conn = sqlite3.connect(legacy)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            "SELECT seq, id, ts, actor_identity, actor_type, action, target, outcome,"
            " detail, prev_hash, hash FROM audit_events ORDER BY seq ASC"
        ).fetchall()
    finally:
        conn.close()
    documents_out: list[tuple[int, Json]] = []
    for row in rows:
        event: Json = {
            "v": 1,
            "id": row["id"],
            "ts": row["ts"],
            "actor": {"identity": row["actor_identity"], "type": row["actor_type"]},
            "action": row["action"],
            "target": row["target"],
            "outcome": row["outcome"],
            "detail": json.loads(row["detail"]),
        }
        seq = int(row["seq"])
        documents_out.append(
            (seq, {**event, "seq": seq, "prev_hash": row["prev_hash"], "hash": row["hash"]})
        )
    return documents_out


def bootstrap_legacy() -> None:
    """One-shot boot export of the legacy SQLite trail into the store (D5).

    Runs only against a store that holds no events and no head mark — any
    recorded state means the store is left untouched, so no existing event
    can ever be overwritten and a second call changes nothing. The legacy
    source is ``OFFTAKE_AUDIT_DB`` when it names an existing regular file,
    else the old default path: missing → no-op, corrupt → loud log and no
    crash. Object-store failures propagate — an unreachable store is a
    configuration error, not an empty trail (D6).
    """
    location = store_location()
    if list_events(location) or read_head_or_none(location) is not None:
        return
    legacy = legacy_db_path()
    if not legacy.is_file():
        return
    try:
        migrated = _legacy_documents(legacy)
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        log.error("audit legacy export failed: cannot read %s: %s", legacy, exc)
        return
    if not migrated:
        return
    for seq, document in migrated:
        try:
            documents.create_if_absent(location, position_key(seq), document)
        except documents.AlreadyExists:
            pass  # a twin boot migrated this position first — byte-identical source
        _advance_head(location, seq)
    log.info("audit legacy store migrated: %d event(s) from %s", len(migrated), legacy)


def read_head_or_none(location: Path | str) -> Json | None:
    """``read_head`` with a corrupt mark counted as absent for the migration gate."""
    try:
        return read_head(location)
    except documents.CorruptDocument:
        return None
