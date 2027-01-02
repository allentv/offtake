"""add-dev-proxy task 2.1: the grant store and pending registrations (D1/D5).

File-backed grants: create/lookup/revoke, restart survival, and the atomic
write that must leave the original intact when the rename fails. Pending
registrations are TTL-bound store records (add-ha-control-plane 3.1):
create → poll → decide, expiry, and the 2×TTL prune that bounds storage.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from offtake import documents, grants


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(grants.DEVICES_FILE_ENV, str(tmp_path / "devices.json"))
    grants.reset()


def record(device_id: str = "dev-1", subject: str = "alice", revoked: bool = False) -> dict:
    return {
        "device_id": device_id,
        "public_key": "-----BEGIN PUBLIC KEY-----\nfake\n-----END PUBLIC KEY-----",
        "subject": subject,
        "label": "laptop",
        "created_at": "2026-12-31T10:00:00+00:00",
        "revoked": revoked,
    }


def _age_pending(request_id: str, age_s: float, **updates) -> None:
    """Rewrite one pending record's clock (the store-level stand-in for time passing)."""
    location = grants._pending_location(request_id)
    assert location is not None
    root, key = location
    stored = documents.get(root, key)
    assert stored is not None
    stored["created_epoch"] = time.time() - age_s
    stored.update(updates)
    documents.put(root, key, stored)


# --- grants: file store ------------------------------------------------------


def test_absent_file_reads_as_empty_store() -> None:
    assert grants.load() == {}
    assert grants.get("dev-1") is None
    assert grants.active("dev-1") is None


def test_put_then_get_round_trips(tmp_path) -> None:
    grants.put(record())
    assert grants.get("dev-1") == record()
    stored = json.loads((tmp_path / "devices.json").read_text(encoding="utf-8"))
    assert stored == {"dev-1": record()}


def test_put_upserts_by_device_id(tmp_path) -> None:
    grants.put(record())
    updated = {**record(), "label": "desktop", "public_key": "-----BEGIN PUBLIC KEY-----\nnew\n-----END PUBLIC KEY-----"}
    grants.put(updated)
    assert grants.load() == {"dev-1": updated}
    assert len(json.loads((tmp_path / "devices.json").read_text())) == 1


def test_active_excludes_revoked_and_unknown() -> None:
    grants.put(record())
    assert grants.active("dev-1") == record()
    revoked = grants.revoke("dev-1")
    assert revoked is not None
    assert revoked["revoked"] is True
    assert grants.get("dev-1") is not None  # still visible, marked revoked
    assert grants.active("dev-1") is None
    assert grants.active("dev-404") is None


def test_revoke_is_idempotent_and_unknown_revocation_is_none() -> None:
    grants.put(record())
    first = grants.revoke("dev-1")
    second = grants.revoke("dev-1")
    assert first == second == {**record(), "revoked": True}
    assert grants.revoke("dev-404") is None


def test_grants_survive_a_restart(tmp_path) -> None:
    grants.put(record())
    # Restart = a fresh read of the same file: nothing else carries over.
    assert grants.load() == {"dev-1": record()}
    assert grants.active("dev-1") is not None


def test_replace_failure_raises_and_leaves_the_original_intact(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "devices.json"
    grants.put(record("dev-1"))
    original = path.read_text(encoding="utf-8")

    def boom(src, dst) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        grants.put(record("dev-2"))

    assert path.read_text(encoding="utf-8") == original  # original untouched
    assert grants.load() == {"dev-1": record()}  # and dev-2 never landed
    # the failed write's temp file was cleaned up (the document helper's
    # mkstemp file shares this dir with the conftest roles.json)
    assert not [p for p in tmp_path.iterdir() if p.name.startswith((".devices.json", ".tmp-"))]


# --- 3.3: restart survival, both backends -----------------------------------


@pytest.mark.parametrize("backend", ["fs", "s3"])
def test_grants_survive_process_replacement(
    tmp_path, monkeypatch: pytest.MonkeyPatch, fake_s3, backend: str
) -> None:
    if backend == "fs":
        monkeypatch.setenv(grants.DEVICES_FILE_ENV, str(tmp_path / "devices.json"))
    else:
        monkeypatch.setenv(grants.DEVICES_FILE_ENV, "s3://state/control-plane/devices.json")
    grants.put(record())
    grants.put(record("dev-2", subject="bob", revoked=True))

    # Replacement process: only the same store root carries over.
    assert grants.load() == {"dev-1": record(), "dev-2": record("dev-2", subject="bob", revoked=True)}
    assert grants.active("dev-1") == record()
    assert grants.active("dev-2") is None  # a revoked grant still reads, still inactive


# --- 5.1: legacy copy-up (D5) -----------------------------------------------


def _write_legacy(tmp_path, monkeypatch: pytest.MonkeyPatch, payload: str) -> Path:
    """Legacy grant store on its old code-default path (cwd-relative ``.offtake/``)."""
    monkeypatch.chdir(tmp_path)
    legacy = grants.LEGACY_DEVICES_FILE
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(payload)
    return legacy


def test_import_legacy_copies_preexisting_local_data_into_an_empty_store(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_legacy(tmp_path, monkeypatch, json.dumps({"dev-1": record()}))

    assert grants.import_legacy() is True

    assert grants.load() == {"dev-1": record()}


def test_import_legacy_never_overwrites_an_existing_store_key(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grants.put(record("dev-live"))
    _write_legacy(tmp_path, monkeypatch, json.dumps({"dev-1": record()}))

    assert grants.import_legacy() is False

    assert grants.load() == {"dev-live": record("dev-live")}


def test_import_legacy_second_start_changes_nothing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_legacy(tmp_path, monkeypatch, json.dumps({"dev-1": record()}))

    assert grants.import_legacy() is True
    assert grants.import_legacy() is False  # second boot: the key is present now

    assert grants.load() == {"dev-1": record()}


def test_import_legacy_warns_and_skips_a_corrupt_legacy_file(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_legacy(tmp_path, monkeypatch, "{not json at all")
    assert grants.import_legacy() is False  # never crash boot, never import garbage

    _write_legacy(tmp_path, monkeypatch, json.dumps(["not", "an", "object"]))
    assert grants.import_legacy() is False

    assert not (tmp_path / "devices.json").exists()  # no garbage landed in the store
    assert grants.load() == {}


def test_import_legacy_propagates_store_write_failures(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_legacy(tmp_path, monkeypatch, json.dumps({"dev-1": record()}))

    def boom(src, dst) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        grants.import_legacy()


# --- pending registrations: create → poll → decide, or lapse ----------------


def test_pending_create_then_get_reports_pending() -> None:
    request_id, created = grants.pending_create("dev-1", "pem", "laptop")
    assert request_id
    assert len(request_id) >= 32
    assert created["device_id"] == "dev-1"
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["status"] == "pending"
    assert "decision" not in polled or polled["decision"] is None


def test_pending_approve_records_subject_and_reads_approved() -> None:
    request_id, _ = grants.pending_create("dev-1", "pem", "laptop")
    decided = grants.pending_decide(request_id, "approved", "alice")
    assert decided is not None
    assert decided["subject"] == "alice"
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["status"] == "approved"
    assert polled["subject"] == "alice"


def test_pending_deny_reads_denied() -> None:
    request_id, _ = grants.pending_create("dev-1", "pem", "laptop")
    assert grants.pending_decide(request_id, "denied", "alice") is not None
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["status"] == "denied"


def test_pending_expires_past_the_ttl_and_cannot_be_decided() -> None:
    request_id, _ = grants.pending_create("dev-1", "pem", "laptop")
    _age_pending(request_id, grants.PENDING_TTL_S + 1)
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["status"] == "expired"
    assert grants.pending_decide(request_id, "approved", "alice") is None  # no late approval


def test_pending_decide_is_single_shot_and_unknown_ids_miss() -> None:
    request_id, _ = grants.pending_create("dev-1", "pem", "laptop")
    assert grants.pending_get("nope") is None
    assert grants.pending_decide("nope", "approved", "alice") is None
    assert grants.pending_decide(request_id, "denied", "alice") is not None
    assert grants.pending_decide(request_id, "approved", "mallory") is None  # already decided
    polled = grants.pending_get(request_id)
    assert polled is not None
    assert polled["subject"] == "alice"  # the first decision stands


def test_pending_prune_drops_records_past_two_ttls_only() -> None:
    old_id, _ = grants.pending_create("dev-old", "pem", "old")
    decided_id, _ = grants.pending_create("dev-decided", "pem", "decided")
    fresh_id, _ = grants.pending_create("dev-fresh", "pem", "fresh")
    _age_pending(old_id, 2 * grants.PENDING_TTL_S + 1)
    _age_pending(decided_id, 2 * grants.PENDING_TTL_S + 1, decision="approved")

    grants.pending_create("dev-new", "pem", "new")  # prune runs on create

    assert grants.pending_get(old_id) is None  # expired and past 2×TTL: gone
    assert grants.pending_get(decided_id) is None  # decided and past 2×TTL: gone
    assert grants.pending_get(fresh_id) is not None  # within 2×TTL: still pollable


def test_reset_clears_every_pending_registration() -> None:
    request_id, _ = grants.pending_create("dev-1", "pem", "laptop")
    grants.reset()
    assert grants.pending_get(request_id) is None
