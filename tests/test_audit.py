"""Audit trail: schema contract, emission seam, object store, retention, verify.

Covers tasks 1.1/1.2/2.1/2.2/2.3 of add-audit-log plus the
add-durable-control-plane-state rework (tasks 4.1–4.3): every catalog
action has a validating example, invalid events are logged and never
written, events persist as one object per event under the store (both
backends), appends never touch existing objects, retention is age-only
and default-off, schema-valid events round-trip byte-identically, and
``offtake audit verify`` maps intact/tampered/missing to exit 0/1/2.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from offtake import audit, audit_store, cli, documents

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


def _stored() -> list[dict[str, Any]]:
    """Every stored event object (envelope included), oldest first."""
    location = audit.store_location()
    rows: list[dict[str, Any]] = []
    for _, key in audit_store.list_events(location):
        document = documents.get(location, key)
        assert document is not None
        rows.append(document)
    return rows


def _key_for(seq: int) -> str:
    for stored_seq, key in audit_store.list_events(audit.store_location()):
        if stored_seq == seq:
            return key
    raise AssertionError(f"no stored event with seq {seq}")


def _backdate(seq: int, ts: str = "2020-01-01T00:00:00.000000Z") -> None:
    """Out-of-band timestamp pin (tests only): rewrite one object's ``ts``."""
    location = audit.store_location()
    key = _key_for(seq)
    document = documents.get(location, key)
    assert document is not None
    document["ts"] = ts
    documents.put(location, key, document)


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


# --- tasks 1.2 / 2.1, change task 4.1: one object per event ---------------------


def test_emit_creates_the_store_and_appends_a_contiguous_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    nested = tmp_path / "deep" / "audit"
    monkeypatch.setenv(audit.DB_ENV, str(nested))
    for index in range(3):
        _emit(detail={"run_id": f"r{index}"})

    assert nested.is_dir()  # object directory created on demand
    rows = _stored()
    assert [row["seq"] for row in rows] == [1, 2, 3]
    assert rows[0]["prev_hash"] == "0" * 64
    for previous, current in itertools.pairwise(rows):
        assert current["prev_hash"] == previous["hash"]

    keys = [key for key in documents.list_keys(nested) if key != audit_store.HEAD_KEY]
    # Key scheme (add-ha-control-plane D4): zero-padded position — the key IS
    # the seq, so a conditional create allocates it; key order = seq order.
    assert keys == sorted(keys)
    assert [audit_store.parse_event_key(key) for key in keys] == [1, 2, 3]
    assert all(re.fullmatch(r"\d{12}\.json", key) for key in keys)
    assert audit_store.read_head(nested) == {"seq": 3}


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
    assert not Path(audit.store_location()).exists()  # nothing was created


def test_unwritable_store_is_logged_without_raising(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")  # a file where a directory must go
    monkeypatch.setenv(audit.DB_ENV, str(blocker / "audit.db"))
    with caplog.at_level(logging.ERROR):
        _emit()  # must not raise
    assert "audit event write failed" in caplog.text


def test_appends_never_modify_existing_objects() -> None:
    _emit(detail={"run_id": "first"})
    before = [json.dumps(row, sort_keys=True) for row in _stored()]
    _emit(detail={"run_id": "second"})
    after = [json.dumps(row, sort_keys=True) for row in _stored()]
    assert after[: len(before)] == before  # byte-for-byte unchanged
    assert [row["seq"] for row in _stored()] == [1, 2]  # no gaps introduced


# --- task 4.1: verify over both backends ---------------------------------------


@pytest.fixture(params=["fs", "s3"])
def audit_backend(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_s3: Any,
):
    """The trail lives on a filesystem directory or an ``s3://`` prefix
    (the in-memory S3 double backs the object-store side)."""
    if request.param == "fs":
        monkeypatch.setenv(audit.DB_ENV, str(tmp_path / "audit"))
    else:
        monkeypatch.setenv(audit.DB_ENV, "s3://audit-bucket/control-plane/audit")
    return request.param


def test_verify_reports_an_unbroken_chain_on_both_backends(
    audit_backend: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    events, _ = audit.query(limit=10)
    assert [event["action"] for event in events] == ["run.rerun", "run.trigger"]
    assert audit.verify() == (2, [])
    assert cli.main(["audit", "verify"]) == cli.EXIT_OK
    assert "2 event(s) verified" in capsys.readouterr().out


def test_verify_detects_a_deleted_trailing_event_on_both_backends(
    audit_backend: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    location = audit.store_location()
    assert documents.delete(location, _key_for(2))  # out-of-band trailing delete
    assert cli.main(["audit", "verify"]) == cli.EXIT_DBT_FAIL
    assert "truncated trail" in capsys.readouterr().err


def test_verify_exits_2_when_the_s3_store_refuses_the_connection(
    monkeypatch: pytest.MonkeyPatch, fake_s3, capsys: pytest.CaptureFixture[str]
) -> None:
    from botocore.exceptions import EndpointConnectionError

    monkeypatch.setenv(audit.DB_ENV, "s3://audit-bucket/control-plane/audit")
    _emit()
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")
    assert cli.main(["audit", "verify"]) == cli.EXIT_CONFIG
    assert "audit store unreadable" in capsys.readouterr().err


# --- task 2.2 / 4.2: retention --------------------------------------------------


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
    rows = _stored()
    assert len(rows) == 1
    assert rows[0]["detail"] == {"run_id": "recent"}
    # the sweep never lowers the high-water mark: the trail still verifies
    assert audit_store.read_head(audit.store_location()) == {"seq": 2}
    assert audit.verify() == (1, [])


def test_sweep_runs_at_startup_and_every_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _emit()
    _backdate(1)
    monkeypatch.setenv(audit.RETENTION_ENV, "30")
    audit.start_retention_sweep(interval_s=3600)
    assert _stored() == []  # startup sweep ran
    assert audit._sweep_thread is not None
    assert audit._sweep_thread.is_alive()
    thread = audit._sweep_thread
    audit.start_retention_sweep(interval_s=3600)  # idempotent: no second thread
    assert audit._sweep_thread is thread


def test_unparseable_retention_keeps_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    _emit()
    _backdate(1)
    monkeypatch.setenv(audit.RETENTION_ENV, "not-a-number")
    assert audit.retention_days() == 0  # fail safe: never delete on a typo
    assert audit.sweep() == 0
    assert len(_stored()) == 1


# --- task 4.2: filters and page boundaries -------------------------------------


def test_query_filters_actor_action_and_since_with_and() -> None:
    _emit(action="apply.approve", identity="alice")
    _backdate(1)
    _emit(action="run.trigger", identity="bob")
    _emit(action="run.trigger", identity="alice")

    by_actor, _ = audit.query(actor="alice", limit=10)
    assert [event["action"] for event in by_actor] == ["run.trigger", "apply.approve"]
    by_action, _ = audit.query(action="run.trigger", limit=10)
    assert len(by_action) == 2
    combined, _ = audit.query(actor="alice", action="run.trigger", limit=10)
    assert [event["id"] for event in combined] == [by_action[0]["id"]]
    newer_only, _ = audit.query(since="2021-01-01T00:00:00Z", limit=10)
    assert len(newer_only) == 2  # the backdated 2020 event is excluded


def test_query_pages_walk_every_event_exactly_once() -> None:
    for index in range(5):
        _emit(detail={"run_id": f"r{index}"})

    pages: list[list[str]] = []
    cursor: str | None = None
    while True:
        events, cursor = audit.query(limit=2, cursor=cursor)
        pages.append([event["id"] for event in events])
        if cursor is None:
            break
    assert [len(page) for page in pages] == [2, 2, 1]  # limit + 1 trick per page
    ids = [event_id for page in pages for event_id in page]
    assert len(set(ids)) == 5  # every event exactly once, newest first
    newest, _ = audit.query(limit=10)
    assert [event["detail"]["run_id"] for event in newest] == ["r4", "r3", "r2", "r1", "r0"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"since": "not-a-timestamp"},
        {"since": "2026-01-01"},  # RFC 3339 requires an offset
        {"limit": 0},
        {"limit": 501},
        {"limit": "abc"},
        {"cursor": "not-a-seq"},
        {"cursor": "0"},
    ],
)
def test_malformed_filter_cursor_or_limit_raises_value_error(kwargs: dict[str, Any]) -> None:
    _emit()
    with pytest.raises(ValueError, match="must"):
        audit.query(**kwargs)


# --- task 4.3: validation before persistence, byte-identical round trip ---------


def test_schema_valid_event_round_trips_byte_identically() -> None:
    _emit(action="run.rerun", target="run:r9", detail={"run_id": "r9"})
    location = audit.store_location()
    entries = audit_store.list_events(location)
    assert len(entries) == 1
    key = entries[0][1]
    raw = documents.read_bytes(location, key)
    assert raw is not None
    stored = json.loads(raw)
    # Bytes at rest are exactly the canonical serialization verify re-reads.
    assert raw == audit_store.canonical_json(stored).encode()

    events, _ = audit.query(limit=10)
    assert len(events) == 1
    event = events[0]
    jsonschema.validate(event, _schema())
    # Same dict out as in: the eight event fields survive storage verbatim.
    assert {field: stored[field] for field in EVENT_FIELDS} == event
    # The stored hash is the sha256 over the canonical event bytes.
    recomputed = hashlib.sha256(
        f"{stored['prev_hash']}\n{audit_store.canonical_json(event)}".encode()
    ).hexdigest()
    assert stored["hash"] == recomputed
    assert audit.verify() == (1, [])  # recomputed hashes still match after read-back


# --- task 2.3: `offtake audit verify` -------------------------------------------


def test_verify_exits_0_on_an_intact_store(capsys: pytest.CaptureFixture[str]) -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    assert cli.main(["audit", "verify"]) == cli.EXIT_OK
    assert "2 event(s) verified" in capsys.readouterr().out


def test_verify_exits_1_after_an_out_of_band_object_edit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _emit()
    location = audit.store_location()
    key = _key_for(1)
    document = documents.get(location, key)
    assert document is not None
    document["detail"] = {"tampered": True}
    documents.put(location, key, document)
    assert cli.main(["audit", "verify"]) == cli.EXIT_DBT_FAIL
    assert "hash mismatch at seq 1" in capsys.readouterr().err


def test_verify_exits_1_after_the_trailing_event_is_deleted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _emit()
    _emit(action="run.rerun", target="run:r1")
    location = audit.store_location()
    assert documents.delete(location, _key_for(2))
    assert cli.main(["audit", "verify"]) == cli.EXIT_DBT_FAIL
    assert "truncated trail" in capsys.readouterr().err


def test_verify_exits_1_when_every_event_is_swept_away(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _emit()
    _backdate(1)
    monkeypatch.setenv(audit.RETENTION_ENV, "30")
    assert audit.sweep() == 1
    assert cli.main(["audit", "verify"]) == cli.EXIT_DBT_FAIL
    assert "every event was deleted" in capsys.readouterr().err


def test_verify_exits_2_on_a_missing_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(audit.DB_ENV, str(tmp_path / "never-written"))
    assert cli.main(["audit", "verify"]) == cli.EXIT_CONFIG
    assert "audit store not found" in capsys.readouterr().err


def test_verify_help_prints_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args(["audit", "verify", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "usage: offtake audit verify" in out

