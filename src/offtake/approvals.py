"""Approval records for gated prod applies (add-prod-apply-approval D2, durable state D1/D3).

One JSON document per run at ``<store-root>/approvals/<run_id>.json`` — the
same key on either backend (filesystem path or ``s3://`` prefix), so the
control-plane API and the scheduler's gate share records without a shared
volume. The record **is** the API payload (no mapping layer): ``run_id``,
``job``, ``status``, ``requester``, ``requested_at``, and — once decided —
``approver``, ``decided_at``, ``reason``.

All IO goes through :mod:`offtake.documents`: atomic local replace or one
``put_object``, absent is a clean miss, an unreachable store raises (D6 —
never silently read as empty), and corrupt content reads as None with a
warning (list skips the bad row). Decisions are serialized by an in-process
lock, giving exactly-once decisions for the single control-plane process.
Run-id path segments are sanitized exactly like ``find_run_snapshot``: the
id stays one segment under ``approvals/`` and can never escape the root.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import artifacts, documents

log = logging.getLogger(__name__)

APPROVALS_DIRNAME = "approvals"
# Known non-user requester for scheduler-created records: it holds no role,
# so any admin may approve it (spec: separation of duties applies only when
# requester and approver are both known identities).
SCHEDULER_REQUESTER = "scheduler"

Json = dict[str, Any]

# One process owns decisions (design D2): create and decide both run their
# read-check-write section under this lock.
_lock = threading.Lock()


class NotFound(Exception):
    """No approval record for this run id (→ 404 ``not_found``)."""


class AlreadyDecided(Exception):
    """The record is no longer pending (→ 409 ``already_decided``)."""


def _root(root: Path | str | None) -> Path | str:
    """The store root: the explicit argument, else ``$OFFTAKE_ARTIFACTS_ROOT``."""
    return artifacts.artifacts_root() if root is None else root


def record_key(run_id: str) -> str | None:
    """``approvals/<run_id>.json`` for a safe run id, else None.

    Rejected rather than escaped: empty, dot-segments, separators (incl.
    encoded ``%2F`` already decoded by the router) and NUL.
    """
    if not run_id or run_id in (".", "..") or any(c in run_id for c in "/\\\x00"):
        return None
    return f"{APPROVALS_DIRNAME}/{run_id}.json"


def record_path(run_id: str, root: Path | str | None = None) -> Path | str | None:
    """The record's location under ``root`` (path or ``s3://`` URI), None for an unsafe id."""
    key = record_key(run_id)
    if key is None:
        return None
    return documents.location(_root(root), key)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _load(root: Path | str, key: str) -> Json | None:
    """The JSON object at ``key``; None when absent or corrupt.

    Corrupt content (not JSON, not an object) logs a warning and reads as
    None — the record was never decidable either way. Store failures
    propagate (D6): an unreachable store is not a missing record.
    """
    try:
        return documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("approval record unreadable at %s: %s", documents.location(root, key), exc)
        return None


def create(run_id: str, job: str, requester: str, root: Path | str | None = None) -> Json:
    """Create the pending record for ``run_id``; idempotent if it exists.

    A record that already exists (API-triggered runs, the DAG's
    ``request_approval`` task, an earlier poke) is returned untouched —
    creation never overwrites a decision (durable state D3).
    """
    key = record_key(run_id)
    if key is None:
        raise ValueError(f"unsafe run id: {run_id!r}")
    store = _root(root)
    with _lock:
        existing = _load(store, key)
        if existing is not None:
            return existing
        record: Json = {
            "run_id": run_id,
            "job": job,
            "status": "pending",
            "requester": requester,
            "requested_at": _now(),
            "approver": None,
            "decided_at": None,
            "reason": None,
        }
        documents.put(store, key, record)
        return record


def read(run_id: str, root: Path | str | None = None) -> Json | None:
    """The record for ``run_id``, or None (absent or unsafe id)."""
    key = record_key(run_id)
    if key is None:
        return None
    with _lock:
        return _load(_root(root), key)


def list_records(root: Path | str | None = None) -> list[Json]:
    """Every record, oldest request first (an approval queue reads FIFO).

    One listing per call over ``approvals/``; unreadable rows are skipped
    with a warning, never raised — the list endpoint must not fail on one
    bad row.
    """
    store = _root(root)
    records: list[Json] = []
    with _lock:
        for key in documents.list_keys(store, APPROVALS_DIRNAME):
            if not key.endswith(".json"):
                continue
            record = _load(store, key)
            if record is not None:
                records.append(record)
    return sorted(records, key=lambda r: (str(r.get("requested_at")), str(r.get("run_id"))))


def decide(
    run_id: str,
    status: str,
    approver: str,
    reason: str | None = None,
    root: Path | str | None = None,
) -> Json:
    """Atomically set ``status`` to ``approved``/``rejected``; exactly once.

    Raises :class:`NotFound` when there is no record and
    :class:`AlreadyDecided` when a concurrent or earlier decision won —
    the loser changes nothing.
    """
    if status not in ("approved", "rejected"):
        raise ValueError(f"invalid decision status: {status!r}")
    key = record_key(run_id)
    if key is None:
        raise NotFound(run_id)
    store = _root(root)
    with _lock:
        record = _load(store, key)
        if record is None:
            raise NotFound(run_id)
        if record.get("status") != "pending":
            raise AlreadyDecided(run_id)
        record.update(
            status=status,
            approver=approver,
            decided_at=_now(),
            reason=reason,
        )
        documents.put(store, key, record)
        return record
