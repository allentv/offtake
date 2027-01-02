"""CI staging-area IO on the store root (add-durable-control-plane-state D3/D7).

Every read and write the pull loop performs against ``<root>/runs/ci/…``
and the ``_ci/worker.json`` heartbeat goes through
:mod:`offtake.documents`, so ui-api stages a run and the runner drains it
through the same key on either backend — no shared volume implied.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from offtake import artifacts, documents

SOURCE_NAME = "source.tar.gz"
RECORD_NAME = "run.json"
LOCK_NAME = "run.lock"
HEARTBEAT_KEY = "_ci/worker.json"

Record = dict[str, Any]


def record_key(run_id: str) -> str:
    return f"runs/ci/{run_id}/{RECORD_NAME}"


def source_key(run_id: str) -> str:
    return f"runs/ci/{run_id}/{SOURCE_NAME}"


def queued_run_ids(root: Path | str) -> list[str]:
    """Run ids holding a staged record, sorted — the queue as the store sees it."""
    run_ids: set[str] = set()
    for key in documents.list_keys(root, "runs/ci"):
        parts = key.split("/")
        if len(parts) == 4 and parts[3] == RECORD_NAME:
            run_ids.add(parts[2])
    return sorted(run_ids)


def read_record(root: Path | str, run_id: str) -> Record | None:
    """The run's status record; None when absent or corrupt (staged by ui-api)."""
    try:
        return documents.get(root, record_key(run_id))
    except documents.CorruptDocument as exc:
        print(f"offtake: ci worker: unreadable record for {run_id}: {exc}", file=sys.stderr)
        return None


def write_record(root: Path | str, run_id: str, record: Record) -> None:
    documents.put(root, record_key(run_id), record)


def write_heartbeat(root: Path | str, payload: Record) -> None:
    documents.put(root, HEARTBEAT_KEY, payload)


def read_source(root: Path | str, run_id: str) -> bytes | None:
    return documents.read_bytes(root, source_key(run_id))


def delete_source(root: Path | str, run_id: str) -> None:
    documents.delete(root, source_key(run_id))


def claim(root: Path | str, run_id: str, token: str) -> bool:
    """Single-winner claim on ``<root>/runs/ci/<run_id>/run.lock`` (D1).

    Filesystem root: ``O_CREAT|O_EXCL`` — exactly one worker's ``os.open``
    succeeds; every loser gets EEXIST and skips the run, so a claimed run
    is never executed twice.

    ``s3://`` root: write-then-read-back of a lock object carrying this
    worker's token — read first (an existing lock means someone already
    won), write the token, then read it back: only the writer whose token
    remains is the winner. S3 offers no portable conditional write and
    design D3 rejected ``If-None-Match`` as unportable across
    S3-compatible stores, so the object lock is last-writer-wins — two
    workers racing one empty lock could both read back their own token.
    **Single-worker-per-deployment is therefore the supported
    object-backend topology** (the runner is one replica in compose and
    Helm); concurrent local workers keep true single-winner semantics via
    the filesystem backend.
    """
    key = f"runs/ci/{run_id}/{LOCK_NAME}"
    if artifacts.is_s3_uri(str(root)):
        if documents.read_bytes(root, key) is not None:
            return False  # already claimed — by us earlier or another worker
        payload = token.encode("utf-8")
        documents.write_bytes(root, key, payload)
        return documents.read_bytes(root, key) == payload
    run_dir = Path(documents.location(root, f"runs/ci/{run_id}"))
    try:
        fd = os.open(run_dir / LOCK_NAME, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token)
    return True