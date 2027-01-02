"""The dual-backend document helper (add-durable-control-plane-state D2/D6).

Every primitive round-trips on both backends — the filesystem path and the
``s3://`` prefix must answer identically, because that is the whole point
of one dispatch point. The failure vocabulary is pinned alongside: absent
is a clean miss, an unreachable store raises, corrupt content is its own
error class, and traversal keys never reach the store.
"""

from __future__ import annotations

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
    with pytest.raises(OSError):
        documents.get(root, ROLES_KEY)


@pytest.mark.parametrize(
    "bad_key",
    ["", "../escape", "/absolute", "a/../b", "a//b", "a/./b", "nul\x00byte"],
    ids=["empty", "traversal", "absolute", "inner-traversal", "empty-segment", "dot-segment", "nul"],
)
def test_unsafe_keys_never_reach_the_store(root, bad_key: str) -> None:
    with pytest.raises(ValueError, match="unsafe store key"):
        documents.location(root, bad_key)
