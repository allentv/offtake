"""Approval record store (add-prod-apply-approval task 2.1, durable-state tasks 2.1/2.2).

Covers the store's guarantees on both backends: sanitized key segments,
atomic create/read/list through the documents helper, corrupt-row policy,
and exactly-once decide — the loser of a concurrent decision raises
``AlreadyDecided`` (the API's 409 semantics) and changes nothing.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from offtake import approvals, artifacts, documents


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    return tmp_path


def test_round_trip_every_record_field(root: Path) -> None:
    record = approvals.create("ship__20261231T000000000000", "ship", "alice", root=root)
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
    assert approvals.read("ship__20261231T000000000000", root=root) == record

    decided = approvals.decide(
        "ship__20261231T000000000000", "rejected", "admin1", reason="not ready", root=root
    )
    assert decided["status"] == "rejected"
    assert decided["approver"] == "admin1"
    assert decided["decided_at"] is not None
    assert decided["reason"] == "not ready"
    assert decided["run_id"] == "ship__20261231T000000000000"
    assert decided["job"] == "ship"
    assert decided["requested_at"] == record["requested_at"]
    # On disk byte-identical to what read returns (the record IS the payload).
    path = approvals.record_path("ship__20261231T000000000000", root)
    assert path is not None
    assert json.loads(Path(path).read_text()) == decided


def test_default_root_resolves_from_the_artifacts_root_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    record = approvals.create("ship__r1", "ship", "alice")  # no root argument
    assert record["status"] == "pending"
    assert (tmp_path / "store" / approvals.APPROVALS_DIRNAME / "ship__r1.json").is_file()


def test_create_is_idempotent_and_never_overwrites_a_decision(root: Path) -> None:
    first = approvals.create("r1", "ship", "alice", root=root)
    approvals.decide("r1", "approved", "admin", root=root)
    again = approvals.create("r1", "ship", "intruder", root=root)
    assert again["status"] == "approved"
    assert again["approver"] == "admin"
    assert again["requester"] == "alice"  # creation never clobbers the record
    assert again["requested_at"] == first["requested_at"]


@pytest.mark.parametrize("run_id", ["", ".", "..", "a/b", "a\\b", "x\x00y", "../etc/passwd", "a%2Fb"])
def test_unsafe_run_ids_have_no_path(run_id: str, root: Path) -> None:
    # %2F arrives already decoded by the router; it must not traverse.
    normalized = run_id.replace("%2F", "/")
    assert approvals.record_path(normalized, root) is None
    assert approvals.read(normalized, root=root) is None
    with pytest.raises(approvals.NotFound):
        approvals.decide(normalized, "approved", "admin", root=root)
    with pytest.raises(ValueError, match="unsafe run id"):
        approvals.create(normalized, "ship", "alice", root=root)


def test_missing_record_reads_none_and_decide_raises_not_found(root: Path) -> None:
    assert approvals.read("ghost", root=root) is None
    with pytest.raises(approvals.NotFound):
        approvals.decide("ghost", "approved", "admin", root=root)


def test_second_decide_loses_with_already_decided(root: Path) -> None:
    approvals.create("r1", "ship", "alice", root=root)
    approvals.decide("r1", "approved", "admin", root=root)
    with pytest.raises(approvals.AlreadyDecided):
        approvals.decide("r1", "rejected", "admin2", reason="changed my mind", root=root)
    record = approvals.read("r1", root=root)
    assert record is not None
    assert record["status"] == "approved"  # the loser changed nothing
    assert record["reason"] is None


def test_concurrent_decides_have_exactly_one_winner(root: Path) -> None:
    approvals.create("r1", "ship", "alice", root=root)
    results: list[str] = []
    barrier = threading.Barrier(2)

    def _decide(approver: str) -> None:
        barrier.wait()
        try:
            approvals.decide("r1", "approved", approver, root=root)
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
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert approvals.list_records(root=root / "absent") == []
    times = iter(["2026-12-31T10:00:00+00:00", "2026-12-31T09:00:00+00:00"])
    monkeypatch.setattr(approvals, "_now", lambda: next(times))
    approvals.create("newer", "ship", "alice", root=root)
    approvals.create("older", "ship", "bob", root=root)
    records = approvals.list_records(root=root)
    assert [r["run_id"] for r in records] == ["older", "newer"]


def test_list_skips_corrupt_files_without_raising(root: Path) -> None:
    approvals.create("good", "ship", "alice", root=root)
    bad = root / approvals.APPROVALS_DIRNAME / "bad.json"
    bad.write_text("{not json")
    records = approvals.list_records(root=root)
    assert [r["run_id"] for r in records] == ["good"]


# --- task 2.1: the same guarantees on an s3:// root --------------------------


@pytest.fixture()
def s3_root(fake_s3) -> str:
    return "s3://approvals-bucket/control-plane"


def test_s3_round_trip_create_decide_and_list(s3_root: str) -> None:
    record = approvals.create("ship__r1", "ship", "alice", root=s3_root)
    assert approvals.read("ship__r1", root=s3_root) == record
    # The record's location is the same key, expressed as an s3 URI.
    assert approvals.record_path("ship__r1", s3_root) == (
        "s3://approvals-bucket/control-plane/approvals/ship__r1.json"
    )

    decided = approvals.decide("ship__r1", "approved", "admin", reason="ok", root=s3_root)
    assert decided["status"] == "approved"
    assert approvals.read("ship__r1", root=s3_root) == decided
    assert [r["run_id"] for r in approvals.list_records(root=s3_root)] == ["ship__r1"]


def test_s3_unsafe_ids_and_missing_records_behave_like_filesystem(s3_root: str) -> None:
    assert approvals.record_path("a/b", s3_root) is None
    assert approvals.read("a/b", root=s3_root) is None
    with pytest.raises(approvals.NotFound):
        approvals.decide("a/b", "approved", "admin", root=s3_root)
    assert approvals.read("ghost", root=s3_root) is None
    with pytest.raises(approvals.NotFound):
        approvals.decide("ghost", "approved", "admin", root=s3_root)


def test_s3_decide_is_exactly_once_and_create_never_clobbers(s3_root: str) -> None:
    approvals.create("r1", "ship", "alice", root=s3_root)
    approvals.decide("r1", "approved", "admin", root=s3_root)
    with pytest.raises(approvals.AlreadyDecided):
        approvals.decide("r1", "rejected", "intruder", root=s3_root)
    again = approvals.create("r1", "ship", "intruder", root=s3_root)
    assert again["status"] == "approved"
    assert again["requester"] == "alice"


def test_s3_list_skips_corrupt_rows(s3_root: str) -> None:
    approvals.create("good", "ship", "alice", root=s3_root)
    documents.write_bytes(s3_root, f"{approvals.APPROVALS_DIRNAME}/bad.json", b"{not json")
    records = approvals.list_records(root=s3_root)
    assert [r["run_id"] for r in records] == ["good"]


def test_s3_unreachable_store_raises_instead_of_reading_empty(
    s3_root: str, fake_s3
) -> None:
    from botocore.exceptions import EndpointConnectionError

    approvals.create("r1", "ship", "alice", root=s3_root)
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://minio:9000")
    with pytest.raises(artifacts.ArtifactStoreError):
        approvals.read("r1", root=s3_root)
    with pytest.raises(artifacts.ArtifactStoreError):
        approvals.list_records(root=s3_root)
    with pytest.raises(artifacts.ArtifactStoreError):
        approvals.decide("r1", "approved", "admin", root=s3_root)
