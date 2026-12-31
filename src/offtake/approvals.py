"""Approval records for gated prod applies (add-prod-apply-approval, design D2).

One JSON file per run under ``<artifacts-mount>/approvals/`` — the shared
mount that already carries run snapshots between ``ui-api`` and the Airflow
container. The record **is** the API payload (no mapping layer): ``run_id``,
``job``, ``status``, ``requester``, ``requested_at``, and — once decided —
``approver``, ``decided_at``, ``reason``.

Writes are atomic (temp file + ``os.replace``) and decisions are serialized
by an in-process lock, giving exactly-once decisions for the single
control-plane process. Run-id path segments are sanitized exactly like
``find_run_snapshot``: the id stays one segment under ``approvals/`` and can
never escape the mount.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .snapshot import ARTIFACTS_MOUNT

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


def record_path(run_id: str, mount: Path = ARTIFACTS_MOUNT) -> Path | None:
    """``<mount>/approvals/<run_id>.json`` for a safe run id, else None.

    Rejected rather than escaped: empty, dot-segments, separators (incl.
    encoded ``%2F`` already decoded by the router) and NUL.
    """
    if not run_id or run_id in (".", "..") or any(c in run_id for c in "/\\\x00"):
        return None
    return mount / APPROVALS_DIRNAME / f"{run_id}.json"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _write(path: Path, record: Json) -> None:
    """Atomic replace: readers never observe a partially written record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _load(path: Path) -> Json | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("approval record unreadable at %s: %s", path, exc)
        return None
    return raw if isinstance(raw, dict) else None


def create(run_id: str, job: str, requester: str, mount: Path = ARTIFACTS_MOUNT) -> Json:
    """Create the pending record for ``run_id``; idempotent if it exists.

    A record that already exists (API-triggered runs, an earlier poke) is
    returned untouched — creation never overwrites a decision.
    """
    path = record_path(run_id, mount)
    if path is None:
        raise ValueError(f"unsafe run id: {run_id!r}")
    with _lock:
        existing = _load(path)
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
        _write(path, record)
        return record


def read(run_id: str, mount: Path = ARTIFACTS_MOUNT) -> Json | None:
    """The record for ``run_id``, or None (absent or unsafe id)."""
    path = record_path(run_id, mount)
    if path is None:
        return None
    with _lock:
        return _load(path)


def list_records(mount: Path = ARTIFACTS_MOUNT) -> list[Json]:
    """Every record, oldest request first (an approval queue reads FIFO).

    One directory read per call; unreadable files are skipped with a
    warning, never raised — the list endpoint must not fail on one bad row.
    """
    root = mount / APPROVALS_DIRNAME
    if not root.is_dir():
        return []
    records: list[Json] = []
    with _lock:
        for path in sorted(root.glob("*.json")):
            record = _load(path)
            if record is not None:
                records.append(record)
    return sorted(records, key=lambda r: (str(r.get("requested_at")), str(r.get("run_id"))))


def decide(
    run_id: str,
    status: str,
    approver: str,
    reason: str | None = None,
    mount: Path = ARTIFACTS_MOUNT,
) -> Json:
    """Atomically set ``status`` to ``approved``/``rejected``; exactly once.

    Raises :class:`NotFound` when there is no record and
    :class:`AlreadyDecided` when a concurrent or earlier decision won —
    the loser changes nothing.
    """
    if status not in ("approved", "rejected"):
        raise ValueError(f"invalid decision status: {status!r}")
    path = record_path(run_id, mount)
    if path is None:
        raise NotFound(run_id)
    with _lock:
        record = _load(path)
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
        _write(path, record)
        return record