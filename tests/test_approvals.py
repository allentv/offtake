"""Approval record store (add-prod-apply-approval task 2.1, design D2).

Covers the store's guarantees: sanitized path segments, atomic
create/read/list, and exactly-once decide — the loser of a concurrent
decision raises ``AlreadyDecided`` (the API's 409 semantics) and changes
nothing.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from offtake import approvals


@pytest.fixture()
def mount(tmp_path: Path) -> Path:
    return tmp_path


def test_round_trip_every_record_field(mount: Path) -> None:
    record = approvals.create("ship__20261231T000000000000", "ship", "alice", mount=mount)
    assert record == {
        "run_id": "ship__20261231T000000000000",
        "job": "ship",
        "status": "pending",
        "requester": "alice",
        "requested_at": record["requested_at"],
        "approver": None,
        "decided_at": None,
        "reason": None,
    }
    assert approvals.read("ship__20261231T000000000000", mount=mount) == record

    decided = approvals.decide(
        "ship__20261231T000000000000", "rejected", "admin1", reason="not ready", mount=mount
    )
    assert decided["status"] == "rejected"
    assert decided["approver"] == "admin1"
    assert decided["decided_at"] is not None
    assert decided["reason"] == "not ready"
    assert decided["run_id"] == "ship__20261231T000000000000"
    assert decided["job"] == "ship"
    assert decided["requested_at"] == record["requested_at"]
    # On disk byte-identical to what read returns (the record IS the payload).
    path = approvals.record_path("ship__20261231T000000000000", mount)
    assert path is not None
    assert json.loads(path.read_text()) == decided


def test_create_is_idempotent_and_never_overwrites_a_decision(mount: Path) -> None:
    first = approvals.create("r1", "ship", "alice", mount=mount)
    approvals.decide("r1", "approved", "admin", mount=mount)
    again = approvals.create("r1", "ship", "intruder", mount=mount)
    assert again["status"] == "approved"
    assert again["approver"] == "admin"
    assert again["requester"] == "alice"  # creation never clobbers the record
    assert again["requested_at"] == first["requested_at"]


@pytest.mark.parametrize("run_id", ["", ".", "..", "a/b", "a\\b", "x\x00y", "../etc/passwd", "a%2Fb"])
def test_unsafe_run_ids_have_no_path(run_id: str, mount: Path) -> None:
    # %2F arrives already decoded by the router; it must not traverse.
    normalized = run_id.replace("%2F", "/")
    assert approvals.record_path(normalized, mount) is None
    assert approvals.read(normalized, mount=mount) is None
    with pytest.raises(approvals.NotFound):
        approvals.decide(normalized, "approved", "admin", mount=mount)
    with pytest.raises(ValueError, match="unsafe run id"):
        approvals.create(normalized, "ship", "alice", mount=mount)


def test_missing_record_reads_none_and_decide_raises_not_found(mount: Path) -> None:
    assert approvals.read("ghost", mount=mount) is None
    with pytest.raises(approvals.NotFound):
        approvals.decide("ghost", "approved", "admin", mount=mount)


def test_second_decide_loses_with_already_decided(mount: Path) -> None:
    approvals.create("r1", "ship", "alice", mount=mount)
    approvals.decide("r1", "approved", "admin", mount=mount)
    with pytest.raises(approvals.AlreadyDecided):
        approvals.decide("r1", "rejected", "admin2", reason="changed my mind", mount=mount)
    record = approvals.read("r1", mount=mount)
    assert record is not None
    assert record["status"] == "approved"  # the loser changed nothing
    assert record["reason"] is None


def test_concurrent_decides_have_exactly_one_winner(mount: Path) -> None:
    approvals.create("r1", "ship", "alice", mount=mount)
    results: list[str] = []
    barrier = threading.Barrier(2)

    def _decide(approver: str) -> None:
        barrier.wait()
        try:
            approvals.decide("r1", "approved", approver, mount=mount)
            results.append("won")
        except approvals.AlreadyDecided:
            results.append("lost")

    threads = [threading.Thread(target=_decide, args=(f"admin{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["lost", "won"]


def test_list_is_oldest_request_first_and_skips_missing_dir(
    mount: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert approvals.list_records(mount=mount / "absent") == []
    times = iter(["2026-12-31T10:00:00+00:00", "2026-12-31T09:00:00+00:00"])
    monkeypatch.setattr(approvals, "_now", lambda: next(times))
    approvals.create("newer", "ship", "alice", mount=mount)
    approvals.create("older", "ship", "bob", mount=mount)
    records = approvals.list_records(mount=mount)
    assert [r["run_id"] for r in records] == ["older", "newer"]


def test_list_skips_corrupt_files_without_raising(mount: Path) -> None:
    approvals.create("good", "ship", "alice", mount=mount)
    bad = mount / approvals.APPROVALS_DIRNAME / "bad.json"
    bad.write_text("{not json")
    records = approvals.list_records(mount=mount)
    assert [r["run_id"] for r in records] == ["good"]