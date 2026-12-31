"""Audit trail: schema contract, emission seam, store, retention, verify (add-audit-log).

Covers tasks 1.1/1.2/2.1/2.2/2.3: every catalog action has a validating
example, invalid events are logged and never written, appends never touch
existing rows, retention is age-only and default-off, and
``offtake audit verify`` maps intact/tampered/missing to exit 0/1/2.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from offtake import audit, cli

TS_RE = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z"
EVENT_FIELDS = {"v", "id", "ts", "actor", "action", "target", "outcome", "detail"}


def _schema() -> dict[str, Any]:
    return json.loads(audit.SCHEMA_PATH.read_text(encoding="utf-8"))


CATALOG: list[str] = _schema()["properties"]["action"]["enum"]


def _example(action: str) -> dict[str, Any]:
    return {
        "v": 1,
        "id": "0197e0d3-5c1b-7c2a-9d3e-8f1a2b3c4d5e",
        "ts": "2026-12-31T12:00:00.000000Z",
        "actor": {"identity": "alice", "type": "human"},
        "action": action,
        "target": "job:nightly",
        "outcome": "success",
        "detail": {},
    }


def _raw_rows() -> list[sqlite3.Row]:
    conn = sqlite3.connect(audit.store_path())
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM audit_events ORDER BY seq ASC").fetchall()
    finally:
        conn.close()


def _backdate(seq: int, ts: str = "2020-01-01T00:00:00.000000Z") -> None:
    """Out-of-band edit (tests only): pin a row's timestamp for retention/since."""
    conn = sqlite3.connect(audit.store_path())
    try:
        conn.execute("UPDATE audit_events SET ts = ? WHERE seq = ?", (ts, seq))
        conn.commit()
    finally:
        conn.close()


def _emit(action: str = "run.trigger", identity: str = "alice", **kwargs: Any) -> None:
    audit.emit(
        identity=identity,
        actor_type=kwargs.pop("actor_type", "human"),
        action=action,
        target=kwargs.pop("target", "job:nightly"),
        outcome=kwargs.pop("outcome", "success"),
        detail=kwargs.pop("detail", {"run_id": "r1"}),
    )


# --- task 1.1: committed schema ------------------------------------------------


@pytest.mark.parametrize("action", CATALOG)
def test_every_catalog_action_has_a_validating_example(action: str) -> None:
    jsonschema.validate(_example(action), _schema())


def test_unknown_action_and_actor_type_fail_validation() -> None:
    unknown_action = _example("run.exfiltrate")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(unknown_action, _schema())
    unknown_actor = _example("run.trigger")
    unknown_actor["actor"]["type"] = "robot"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(unknown_actor, _schema())


def test_shape_is_closed_and_formats_are_pinned() -> None:
    schema = _schema()
    assert schema["properties"]["v"]["const"] == 1
    assert schema["additionalProperties"] is False
    broken: list[dict[str, Any]] = []
    extra_field = _example("run.trigger")
    extra_field["seq"] = 1
    broken.append(extra_field)
    missing = _example("run.trigger")
    del missing["detail"]
    broken.append(missing)
    bad_ts = _example("run.trigger")
    bad_ts["ts"] = "2026-12-31T12:00:00Z"  # not fixed precision
    broken.append(bad_ts)
    bad_id = _example("run.trigger")
    bad_id["id"] = "not-a-uuid"
    broken.append(bad_id)
    bare_target = _example("run.trigger")
    bare_target["target"] = "nightly"  # no <kind>: prefix
    broken.append(bare_target)
    for event in broken:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(event, schema)


# --- tasks 1.2 / 2.1: emission and store ---------------------------------------


def test_emit_creates_the_store_and_appends_a_contiguous_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    nested = tmp_path / "deep" / "audit.db"
    monkeypatch.setenv(audit.DB_ENV, str(nested))
    for index in range(3):
        _emit(detail={"run_id": f"r{index}"})

    assert nested.is_file()  # parent dir created on demand
    rows = _raw_rows()
    assert [row["seq"] for row in rows] == [1, 2, 3]
    assert rows[0]["prev_hash"] == "0" * 64
    for previous, current in itertools.pairwise(rows):
        assert current["prev_hash"] == previous["hash"]


def test_persisted_events_carry_all_eight_fields_and_fixed_precision_ts() -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    events, next_cursor = audit.query(limit=10)
    assert next_cursor is None
    assert len(events) == 2
    ids = set()
    for event in events:
        assert set(event) == EVENT_FIELDS
        jsonschema.validate(event, _schema())
        assert re.fullmatch(TS_RE, event["ts"])
        ids.add(event["id"])
    assert len(ids) == 2  # unique ids
    # Fixed precision: lexicographic order equals chronological order, so a
    # since bound taken from a stored ts compares correctly.
    older, newer = sorted(event["ts"] for event in events)
    since, _ = audit.query(since=older, limit=10)
    assert len(since) == 2  # inclusive lower bound
    only_newer, _ = audit.query(since=newer, limit=10)
    assert [event["ts"] for event in only_newer] == [newer]


def test_invalid_event_is_logged_and_never_written(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        audit.emit(
            identity="alice",
            actor_type="human",
            action="run.not-in-the-catalog",
            target="job:nightly",
            outcome="success",
        )
    assert "invalid audit event dropped" in caplog.text
    assert not audit.store_path().is_file()  # nothing was created


def test_unwritable_store_is_logged_without_raising(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")  # a file where a directory must go
    monkeypatch.setenv(audit.DB_ENV, str(blocker / "audit.db"))
    with caplog.at_level(logging.ERROR):
        _emit()  # must not raise
    assert "audit event write failed" in caplog.text


def test_appends_never_modify_existing_rows() -> None:
    _emit(detail={"run_id": "first"})
    before = [dict(row) for row in _raw_rows()]
    _emit(detail={"run_id": "second"})
    after = [dict(row) for row in _raw_rows()]
    assert after[: len(before)] == before  # byte-for-byte unchanged
    assert [row["seq"] for row in after] == [1, 2]  # no gaps introduced


# --- task 2.2: retention -------------------------------------------------------


def test_default_retention_keeps_arbitrarily_old_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _emit()
    _backdate(1)
    monkeypatch.delenv(audit.RETENTION_ENV, raising=False)
    events, _ = audit.query(limit=10)
    assert len(events) == 1  # a six-year-old event is still returned
    assert audit.sweep() == 0  # unset retention never deletes
    events, _ = audit.query(limit=10)
    assert len(events) == 1


def test_positive_retention_filters_reads_then_sweeps_by_age(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _emit(detail={"run_id": "old"})
    _backdate(1)
    _emit(detail={"run_id": "recent"})

    monkeypatch.setenv(audit.RETENTION_ENV, "30")
    events, _ = audit.query(limit=10)
    assert [event["detail"]["run_id"] for event in events] == ["recent"]  # absent from queries

    monkeypatch.delenv(audit.RETENTION_ENV, raising=False)
    events, _ = audit.query(limit=10)  # same store, retention unset
    assert len(events) == 2  # the old event is still there to keep

    monkeypatch.setenv(audit.RETENTION_ENV, "30")
    assert audit.sweep() == 1  # age-only physical delete
    rows = _raw_rows()
    assert len(rows) == 1 and rows[0]["detail"] == '{"run_id":"recent"}'  # canonical JSON


def test_sweep_runs_at_startup_and_every_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _emit()
    _backdate(1)
    monkeypatch.setenv(audit.RETENTION_ENV, "30")
    audit.start_retention_sweep(interval_s=3600)
    assert [row["seq"] for row in _raw_rows()] == []  # startup sweep ran
    assert audit._sweep_thread is not None and audit._sweep_thread.is_alive()
    thread = audit._sweep_thread
    audit.start_retention_sweep(interval_s=3600)  # idempotent: no second thread
    assert audit._sweep_thread is thread


def test_unparseable_retention_keeps_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    _emit()
    _backdate(1)
    monkeypatch.setenv(audit.RETENTION_ENV, "not-a-number")
    assert audit.retention_days() == 0  # fail safe: never delete on a typo
    assert audit.sweep() == 0
    assert len(_raw_rows()) == 1


# --- task 2.3: `offtake audit verify` ------------------------------------------


def test_verify_exits_0_on_an_intact_store(capsys: pytest.CaptureFixture[str]) -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    assert cli.main(["audit", "verify"]) == cli.EXIT_OK
    assert "2 event(s) verified" in capsys.readouterr().out


def test_verify_exits_1_after_an_out_of_band_row_edit(capsys: pytest.CaptureFixture[str]) -> None:
    _emit()
    conn = sqlite3.connect(audit.store_path())
    try:
        conn.execute("UPDATE audit_events SET detail = '{\"tampered\": true}' WHERE seq = 1")
        conn.commit()
    finally:
        conn.close()
    assert cli.main(["audit", "verify"]) == cli.EXIT_DBT_FAIL
    assert "hash mismatch at seq 1" in capsys.readouterr().err


def test_verify_exits_1_after_the_trailing_row_is_deleted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    conn = sqlite3.connect(audit.store_path())
    try:
        conn.execute("DELETE FROM audit_events WHERE seq = 2")
        conn.commit()
    finally:
        conn.close()
    assert cli.main(["audit", "verify"]) == cli.EXIT_DBT_FAIL
    assert "truncated trail" in capsys.readouterr().err


def test_verify_exits_2_on_a_missing_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(audit.DB_ENV, str(tmp_path / "never-written.db"))
    assert cli.main(["audit", "verify"]) == cli.EXIT_CONFIG
    assert "audit store not found" in capsys.readouterr().err


def test_verify_help_prints_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args(["audit", "verify", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "usage: offtake audit verify" in out
