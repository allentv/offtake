"""The dual-backend document helper (add-durable-control-plane-state D2/D6).

Every primitive round-trips on both backends — the filesystem path and the
``s3://`` prefix must answer identically, because that is the whole point
of one dispatch point. The failure vocabulary is pinned alongside: absent
is a clean miss, an unreachable store raises, corrupt content is its own
error class, and traversal keys never reach the store.
"""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import EndpointConnectionError

from offtake import documents
from offtake.artifacts import ArtifactStoreError

ROLES_KEY = "control-plane/roles.json"


@pytest.fixture(params=["fs", "s3"])
def root(request, tmp_path, fake_s3):
    """The same logical root on each backend: fs path or s3:// prefix."""
    if request.param == "fs":
        return tmp_path / "store"
    return "s3://store/root"


# --- 1.1: a document round-trips through each primitive on both backends ----


def test_document_round_trips_through_every_primitive(root) -> None:
    assert documents.get(root, ROLES_KEY) is None  # absent key: a clean miss

    written = documents.put(root, ROLES_KEY, {"amy": "admin"})
    assert str(written).endswith("control-plane/roles.json")
    assert documents.get(root, ROLES_KEY) == {"amy": "admin"}
    assert documents.list_keys(root, "control-plane") == [ROLES_KEY]

    assert documents.delete(root, ROLES_KEY) is True
    assert documents.get(root, ROLES_KEY) is None
    assert documents.delete(root, ROLES_KEY) is False  # deleting a miss stays clean
    assert documents.list_keys(root) == []


def test_list_keys_covers_nested_keys_sorted_and_relative(root) -> None:
    documents.put(root, "control-plane/audit/2-a.json", {"seq": 2})
    documents.put(root, "control-plane/audit/1-b.json", {"seq": 1})
    documents.put(root, "approvals/run-1.json", {"status": "pending"})
    assert documents.list_keys(root, "control-plane/audit") == [
        "control-plane/audit/1-b.json",
        "control-plane/audit/2-a.json",
    ]
    assert documents.list_keys(root, "approvals") == ["approvals/run-1.json"]


def test_bucket_root_s3_prefix_still_finds_records(fake_s3) -> None:
    # Acceptance finding (add-ha-phase2-deployment): a bucket-root s3://
    # store (no path prefix) plus a key prefix used to build a leading-slash
    # Prefix ("/approvals/") that matches nothing — listings read empty
    # while get/put on the same keys succeeded, so every list endpoint
    # (apply-requests, roles, audit chain) was silently empty on such roots.
    root = "s3://store"
    documents.put(root, "approvals/run-1.json", {"status": "pending"})
    assert documents.list_keys(root, "approvals") == ["approvals/run-1.json"]
    assert documents.list_keys(root) == ["approvals/run-1.json"]


def test_bytes_round_trip_preserves_binary_payloads(root) -> None:
    # CI staging uploads a gzip tar: non-UTF-8 bytes must survive verbatim.
    payload = b"\x1f\x8b\x08\x00\xff\xfe\xfd"
    documents.write_bytes(root, "runs/ci/run-1/source.tar.gz", payload)
    assert documents.read_bytes(root, "runs/ci/run-1/source.tar.gz") == payload
    assert documents.read_bytes(root, "runs/ci/run-9/source.tar.gz") is None


def test_put_leaves_only_the_document_on_both_backends(root) -> None:
    documents.put(root, ROLES_KEY, {"amy": "admin"})
    assert documents.list_keys(root) == [ROLES_KEY]


# --- 1.2: unreachable is not empty; absent is a clean miss ------------------


def test_refused_connection_raises_instead_of_missing(fake_s3) -> None:
    root = "s3://store/root"
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")
    with pytest.raises(ArtifactStoreError, match="cannot reach"):
        documents.get(root, ROLES_KEY)
    with pytest.raises(ArtifactStoreError, match="cannot reach"):
        documents.put(root, ROLES_KEY, {"amy": "admin"})
    with pytest.raises(ArtifactStoreError, match="cannot reach"):
        documents.list_keys(root)
    with pytest.raises(ArtifactStoreError, match="cannot reach"):
        documents.delete(root, ROLES_KEY)


def test_corrupt_content_is_its_own_error_class(root) -> None:
    documents.write_bytes(root, ROLES_KEY, b"{not json at all")
    with pytest.raises(documents.CorruptDocument, match="not valid JSON"):
        documents.get(root, ROLES_KEY)
    documents.write_bytes(root, "control-plane/list.json", b"[1, 2]")
    with pytest.raises(documents.CorruptDocument, match="not a JSON object"):
        documents.get(root, "control-plane/list.json")


def test_filesystem_failure_raises_rather_than_reading_as_absent(tmp_path) -> None:
    root = tmp_path / "root"
    root.write_text("a regular file, not a directory")  # a misconfigured root
    with pytest.raises(OSError, match="Not a directory"):
        documents.get(root, ROLES_KEY)


@pytest.mark.parametrize(
    "bad_key",
    ["", "../escape", "/absolute", "a/../b", "a//b", "a/./b", "nul\x00byte"],
    ids=["empty", "traversal", "absolute", "inner-traversal", "empty-segment", "dot-segment", "nul"],
)
def test_unsafe_keys_never_reach_the_store(root, bad_key: str) -> None:
    with pytest.raises(ValueError, match="unsafe store key"):
        documents.location(root, bad_key)


# --- add-ha-control-plane D1: conditional writes ----------------------------


def test_pinned_boto3_models_the_conditional_put_headers() -> None:
    # Task 1.1's version check: the approved pin must model both members.
    import boto3

    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="a", aws_secret_access_key="b"
    )
    members = client.meta.service_model.operation_model("PutObject").input_shape.members
    assert "IfNoneMatch" in members
    assert "IfMatch" in members


def test_create_if_absent_is_refused_when_the_key_exists(root) -> None:
    documents.create_if_absent(root, ROLES_KEY, {"amy": "admin"})  # first creator wins
    with pytest.raises(documents.AlreadyExists, match="already exists"):
        documents.create_if_absent(root, ROLES_KEY, {"eve": "admin"})  # second creator refused
    assert documents.get(root, ROLES_KEY) == {"amy": "admin"}  # first creator's record intact


def test_update_if_rejects_a_stale_version(root) -> None:
    documents.put(root, ROLES_KEY, {"amy": "admin"})
    found = documents.get_with_version(root, ROLES_KEY)
    assert found is not None
    _doc, version = found
    documents.update_if(root, ROLES_KEY, {"amy": "viewer"}, version)  # the fresh version wins
    with pytest.raises(documents.PreconditionFailed):
        documents.update_if(root, ROLES_KEY, {"eve": "admin"}, version)  # stale now
    assert documents.get(root, ROLES_KEY) == {"amy": "viewer"}  # only the winner persisted


def test_losing_writer_observes_the_persisted_value(root) -> None:
    # The control-plane-state atomicity scenario, both writers on one read version.
    documents.put(root, ROLES_KEY, {"role": "viewer"})
    found = documents.get_with_version(root, ROLES_KEY)
    assert found is not None
    _doc, shared = found
    documents.update_if(root, ROLES_KEY, {"role": "admin"}, shared)  # writer A wins
    with pytest.raises(documents.PreconditionFailed):
        documents.update_if(root, ROLES_KEY, {"role": "none"}, shared)  # writer B's precondition

    seen: list[dict[str, Any]] = []

    def decide(current: dict[str, Any] | None) -> dict[str, Any]:
        assert current is not None
        seen.append(current)
        return {**current, "decided-by": "B"}

    result = documents.update(root, ROLES_KEY, decide)
    assert seen == [{"role": "admin"}]  # B re-read the persisted winner before deciding
    assert result == {"role": "admin", "decided-by": "B"}
    assert documents.get(root, ROLES_KEY) == result  # and nothing acknowledged was lost


def test_update_creates_when_absent_and_bounds_its_retries(root, monkeypatch) -> None:
    assert documents.update(root, "control-plane/new.json", lambda _current: {"n": 1}) == {"n": 1}
    assert documents.get(root, "control-plane/new.json") == {"n": 1}
    documents.put(root, ROLES_KEY, {"n": 0})  # the record the conflicting writers fight over

    calls = {"n": 0}

    def always_conflict(current: dict[str, Any] | None) -> dict[str, Any]:
        calls["n"] += 1
        return {"n": calls["n"] or 1}

    def refuse(*_args: object, **_kwargs: object) -> str:
        raise documents.PreconditionFailed("stale")

    monkeypatch.setattr(documents, "update_if", refuse)
    with pytest.raises(documents.UpdateConflict, match="no clean write"):
        documents.update(root, ROLES_KEY, always_conflict, retries=3)
    assert calls["n"] == 3  # re-read each attempt, then a distinct conflict outcome


def test_update_propagates_a_decision_outcome_without_retrying(root) -> None:
    documents.put(root, ROLES_KEY, {"decided": True})
    calls = {"n": 0}

    def already_decided(current: dict[str, Any] | None) -> dict[str, Any]:
        calls["n"] += 1
        raise ValueError(f"already decided: {current}")

    with pytest.raises(ValueError, match="already decided"):
        documents.update(root, ROLES_KEY, already_decided)
    assert calls["n"] == 1  # decision outcomes decide once, on the value read now


def test_probe_passes_on_the_filesystem(tmp_path) -> None:
    root = tmp_path / "store"
    documents.verify_conditional_writes(root)  # link + content-hash CAS always hold
    documents.verify_conditional_writes(root)  # restart re-proves against the existing key


def test_probe_refuses_a_store_that_overwrites_the_create(tmp_path, monkeypatch) -> None:
    def unconditional_create(root, key, document):  # a backend that ignores If-None-Match
        documents.put(root, key, document)
        return str(documents.location(root, key))

    monkeypatch.setattr(documents, "create_if_absent", unconditional_create)
    with pytest.raises(documents.ConditionalWriteUnsupported, match="create_if_absent"):
        documents.verify_conditional_writes(tmp_path / "store")


def test_probe_refuses_a_store_that_accepts_a_stale_update(tmp_path, monkeypatch) -> None:
    def unconditional_update(root, key, document, **_kwargs):  # ignores If-Match
        documents.put(root, key, document)
        return str(documents.location(root, key))

    monkeypatch.setattr(documents, "update_if", unconditional_update)
    with pytest.raises(documents.ConditionalWriteUnsupported, match="update_if"):
        documents.verify_conditional_writes(tmp_path / "store")


def test_list_keys_ignores_conditional_write_lock_sidecars(root) -> None:
    documents.put(root, ROLES_KEY, {"amy": "admin"})
    documents.write_bytes(root, f"{ROLES_KEY}.lock", b"")  # the sidecar update_if leaves behind
    assert documents.list_keys(root, "control-plane") == [ROLES_KEY]
    assert documents.list_keys(root) == [ROLES_KEY]
