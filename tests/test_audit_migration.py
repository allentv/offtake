"""Legacy audit bootstrap: one-shot SQLite → object-store export (task 5.1).

``audit.bootstrap_legacy()`` runs at boot: against an empty store it copies
the legacy SQLite trail up — seq order, hashes, and chain byte-exact so
``verify`` passes over the migrated trail — and it never overwrites an
existing event, changes nothing on a second call, no-ops without a legacy
store, and logs (never crashes) on a corrupt one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import uuid
from pathlib import Path

import pytest

from offtake import artifacts, audit, audit_store, documents


def _stored() -> list[dict]:
    """Every stored event object (envelope included), oldest first."""
    location = audit.store_location()
    rows: list[dict] = []
    for _, key in audit_store.list_events(location):
        document = documents.get(location, key)
        assert document is not None
        rows.append(document)
    return rows


def _emit() -> None:
    audit.emit(
        identity="alice",
        actor_type="human",
        action="run.trigger",
        target="job:nightly",
        outcome="success",
        detail={"run_id": "fresh"},
    )


def _write_legacy_db(path: Path, count: int = 3) -> None:
    """A legacy SQLite trail in the retired schema, chained as emit did."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE audit_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE"
            " NOT NULL, ts TEXT NOT NULL, actor_identity TEXT NOT NULL,"
            " actor_type TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL,"
            " outcome TEXT NOT NULL, detail TEXT NOT NULL, prev_hash TEXT NOT NULL,"
            " hash TEXT NOT NULL)"
        )
        prev_hash = "0" * 64
        for index in range(count):
            event = {
                "v": 1,
                "id": str(uuid.uuid4()),
                "ts": f"2026-01-{10 + index:02d}T12:00:00.000000Z",
                "actor": {"identity": "alice", "type": "human"},
                "action": "run.trigger",
                "target": "job:nightly",
                "outcome": "success",
                "detail": {"run_id": f"r{index}"},
            }
            hash_ = hashlib.sha256(
                f"{prev_hash}\n{audit_store.canonical_json(event)}".encode()
            ).hexdigest()
            conn.execute(
                "INSERT INTO audit_events (id, ts, actor_identity, actor_type, action,"
                " target, outcome, detail, prev_hash, hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event["id"],
                    event["ts"],
                    "alice",
                    "human",
                    "run.trigger",
                    "job:nightly",
                    "success",
                    audit_store.canonical_json(event["detail"]),
                    prev_hash,
                    hash_,
                ),
            )
            prev_hash = hash_
        conn.commit()
    finally:
        conn.close()


def _legacy_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """``OFFTAKE_AUDIT_DB`` names the legacy file; the object store derives from a tmp root."""
    legacy = tmp_path / "legacy-audit.db"
    monkeypatch.setenv(audit.DB_ENV, str(legacy))
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    return legacy


def test_bootstrap_exports_the_legacy_trail_into_an_empty_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    legacy = _legacy_env(monkeypatch, tmp_path)
    _write_legacy_db(legacy, count=3)
    audit.bootstrap_legacy()

    location = audit.store_location()
    assert location == Path(tmp_path / "store") / "control-plane" / "audit"
    rows = _stored()
    assert [row["seq"] for row in rows] == [1, 2, 3]

    # Byte-exact: ids, timestamps, prev-hash chain and hashes all preserved.
    conn = sqlite3.connect(legacy)
    conn.row_factory = sqlite3.Row
    try:
        legacy_rows = conn.execute("SELECT * FROM audit_events ORDER BY seq ASC").fetchall()
    finally:
        conn.close()
    for stored_row, legacy_row in zip(rows, legacy_rows, strict=True):
        assert stored_row["seq"] == legacy_row["seq"]
        assert stored_row["id"] == legacy_row["id"]
        assert stored_row["ts"] == legacy_row["ts"]
        assert stored_row["prev_hash"] == legacy_row["prev_hash"]
        assert stored_row["hash"] == legacy_row["hash"]
    assert audit_store.read_head(location) == {"seq": 3}
    assert audit.verify() == (3, [])  # chain intact over the migrated trail


def test_bootstrap_never_overwrites_an_existing_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    legacy = _legacy_env(monkeypatch, tmp_path)
    _write_legacy_db(legacy, count=3)
    _emit()  # the store already holds an event of its own
    before = [json.dumps(row, sort_keys=True) for row in _stored()]

    audit.bootstrap_legacy()

    after = [json.dumps(row, sort_keys=True) for row in _stored()]
    assert after == before  # fresh event untouched, legacy not imported


def test_bootstrap_is_idempotent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    legacy = _legacy_env(monkeypatch, tmp_path)
    _write_legacy_db(legacy, count=2)
    audit.bootstrap_legacy()

    location = audit.store_location()
    snapshot = {key: documents.read_bytes(location, key) for key in documents.list_keys(location)}
    audit.bootstrap_legacy()  # second call changes nothing
    after = {key: documents.read_bytes(location, key) for key in documents.list_keys(location)}
    assert after == snapshot


def test_bootstrap_without_legacy_is_a_noop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(audit.DB_ENV, str(tmp_path / "audit"))  # object dir, no legacy file
    monkeypatch.setattr(audit_store, "LEGACY_DB", tmp_path / "absent-offtake-audit.db")
    audit.bootstrap_legacy()
    assert not Path(audit.store_location()).exists()  # nothing created


def test_bootstrap_with_a_corrupt_legacy_logs_and_does_not_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    legacy = _legacy_env(monkeypatch, tmp_path)
    legacy.write_bytes(b"definitely not a sqlite database")
    with caplog.at_level(logging.ERROR):
        audit.bootstrap_legacy()  # must not raise
    assert "audit legacy export failed" in caplog.text
    assert not Path(audit.store_location()).exists()
