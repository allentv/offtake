"""Audit appends under concurrent processes (add-ha-control-plane task 5.1).

Two properties make the position-keyed protocol (design D4) real: events
appended by two processes at the same time still land on contiguous,
duplicate-free positions that verify clean, and a trail left behind in the
predecessor key layout (``<seq>-<id>.json``) verifies 0 and extends at the
right position — an upgraded store behaves as if always single-writer.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from two_process import run_in_process

from offtake import audit, audit_store, cli, documents

CHILD = """
import json
import time

from offtake import audit


def _has(run_id):
    events, _ = audit.query(limit=500)
    return any(event["detail"].get("run_id") == run_id for event in events)


for _ in range(400):  # rendezvous: parent's seed event proves it is ready
    if _has("seed"):
        break
    time.sleep(0.05)
else:
    raise SystemExit("parent's seed event never became visible")

for index in range(12):
    audit.emit(
        identity="child",
        actor_type="human",
        action="run.trigger",
        target="job:nightly",
        outcome="success",
        detail={"run_id": f"c{index}"},
    )
    time.sleep(0.01)
print(json.dumps({"emitted": 12}))
"""

EVENTS_PER_SIDE = 12
SEED_EVENTS = 1  # the parent's rendezvous event


def _emit(identity: str, run_id: str) -> None:
    audit.emit(
        identity=identity,
        actor_type="human",
        action="run.trigger",
        target="job:nightly",
        outcome="success",
        detail={"run_id": run_id},
    )


def _wait_for_child_appends(timeout: float = 30.0) -> None:
    """Block until the child process has appended its first event."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events, _ = audit.query(limit=500)
        if any(str(event["detail"].get("run_id", "")).startswith("c") for event in events):
            return
        time.sleep(0.05)
    raise AssertionError("second process never started appending")


def test_concurrent_appends_keep_positions_contiguous(shared_root, capsys) -> None:
    _emit("parent", "seed")  # rendezvous marker: the child waits for this
    with ThreadPoolExecutor(max_workers=1) as pool:
        child = pool.submit(run_in_process, CHILD)
        _wait_for_child_appends()
        # Append alongside the child: both processes race for the same positions.
        for index in range(EVENTS_PER_SIDE):
            _emit("parent", f"p{index}")
            time.sleep(0.01)
        child.result(timeout=60)

    location = audit.store_location()
    entries = audit_store.list_events(location)
    total = SEED_EVENTS + 2 * EVENTS_PER_SIDE
    seqs = [seq for seq, _ in entries]
    assert seqs == list(range(1, total + 1))  # strictly increasing: no gaps, no duplicates
    for seq, key in entries:
        document = documents.get(location, key)
        assert document is not None
        assert document["seq"] == seq  # the key is the position in both layouts

    events, _ = audit.query(limit=500)
    assert sum(event["actor"]["identity"] == "child" for event in events) == EVENTS_PER_SIDE
    assert sum(event["actor"]["identity"] == "parent" for event in events) == (
        SEED_EVENTS + EVENTS_PER_SIDE
    )

    assert audit.verify() == (total, [])
    assert cli.main(["audit", "verify"]) == cli.EXIT_OK
    assert f"{total} event(s) verified" in capsys.readouterr().out


def test_a_trail_spanning_both_key_layouts_verifies_clean(capsys) -> None:
    """An upgraded store (legacy ``<seq>-<id>.json`` events) still verifies 0,
    and the position-keyed append extends it at max+1 off the legacy hash."""
    location = audit.store_location()
    event = {
        "v": 1,
        "id": str(uuid.uuid4()),
        "ts": "2026-12-01T10:00:00.000000Z",
        "actor": {"identity": "alice", "type": "human"},
        "action": "run.trigger",
        "target": "job:nightly",
        "outcome": "success",
        "detail": {"run_id": "legacy"},
    }
    hash_ = hashlib.sha256(
        f"{audit_store.GENESIS_HASH}\n{audit_store.canonical_json(event)}".encode()
    ).hexdigest()
    legacy_key = f"{1:012d}-{event['id']}.json"
    documents.put(
        location,
        legacy_key,
        {**event, "seq": 1, "prev_hash": audit_store.GENESIS_HASH, "hash": hash_},
    )
    documents.put(location, audit_store.HEAD_KEY, {"seq": 1})

    _emit("parent", "fresh")  # allocates position 2 off the legacy layout's max

    entries = audit_store.list_events(location)
    assert [seq for seq, _ in entries] == [1, 2]
    assert entries[0][1] == legacy_key  # the legacy object is untouched
    events, _ = audit.query(limit=10)
    assert [event["detail"]["run_id"] for event in events] == ["fresh", "legacy"]
    assert audit.verify() == (2, [])
    assert cli.main(["audit", "verify"]) == cli.EXIT_OK
    assert "2 event(s) verified" in capsys.readouterr().out


def test_lost_position_races_retry_boundedly_then_fail_loudly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A lost position race re-lists and retries; exhausting the budget follows
    the existing append write-failure contract (log, never raise — D3)."""
    real_create = documents.create_if_absent
    calls = {"count": 0}

    def _fail_once(root, key, document):
        calls["count"] += 1
        if calls["count"] == 1:
            raise documents.AlreadyExists(f"{key} already exists")
        return real_create(root, key, document)

    monkeypatch.setattr(documents, "create_if_absent", _fail_once)
    _emit("parent", "retry")  # first attempt loses the race, the retry allocates
    entries = audit_store.list_events(audit.store_location())
    assert [seq for seq, _ in entries] == [1]

    def _always_conflict(root, key, document):
        calls["count"] += 1
        raise documents.AlreadyExists(f"{key} already exists")

    calls["count"] = 0
    monkeypatch.setattr(documents, "create_if_absent", _always_conflict)
    with caplog.at_level(logging.ERROR):
        _emit("parent", "exhausted")  # must not raise
    assert calls["count"] == audit_store.APPEND_ATTEMPTS  # bounded, then surfaced
    assert "audit event write failed" in caplog.text
