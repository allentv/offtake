"""add-machine-credentials 1.1/1.2: the credential store (D2/D6).

Store tests cover issue→validate, hash-only storage, immediate revocation,
rotation, expiry via an injected clock, cross-process reload, both-backend
restart survival, and the D5 legacy copy-up. The fail-closed route→scope
registry (D4) lives in ``tests/test_credentials_registry.py`` — split to
stay under the test-file length budget.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest
from two_process import run_in_process

from offtake import artifacts
from offtake.credentials import (
    PROJECT_DIR_ENV,
    STORE_ENV,
    CredentialStore,
    UnknownCredential,
    UnknownScope,
    default_store,
    import_legacy,
    store_location,
)


class FakeClock:
    """Deterministic stand-in for ``time.time`` — no sleeps anywhere."""

    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(tmp_path, clock) -> CredentialStore:
    return CredentialStore(tmp_path / "credentials.json", clock=clock)


# --- 1.1: issue / validate round trip ---------------------------------------


def test_issue_validate_round_trip(store: CredentialStore, clock: FakeClock) -> None:
    created, token = store.issue("ci", ["ci:run"])
    assert created["name"] == "ci"
    assert created["subject"] == "ci"  # defaults to the name
    assert created["scopes"] == ["ci:run"]
    assert "token_hash" not in created
    assert created["created_at"] == clock()

    clock.advance(5)
    entry = store.validate(token)
    assert entry is not None
    assert entry["id"] == created["id"]
    assert entry["subject"] == "ci"
    assert entry["scopes"] == ["ci:run"]
    assert entry["created_at"] == clock() - 5
    assert entry["last_used_at"] == clock()  # refreshed on every successful validation
    assert "token_hash" not in entry


def test_issue_honors_an_explicit_subject(store: CredentialStore) -> None:
    created, _ = store.issue("ci", ["ci:run"], subject="ci-bot")
    assert created["subject"] == "ci-bot"


def test_storage_holds_only_the_hash(tmp_path, clock) -> None:
    path = tmp_path / "credentials.json"
    store = CredentialStore(path, clock=clock)
    created, token = store.issue("ci", ["ci:run"])
    _, _, secret = token.split("_", 2)

    on_disk = path.read_text()
    assert token not in on_disk
    assert secret not in on_disk

    raw = json.loads(on_disk)
    assert raw[created["id"]]["token_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert raw[created["id"]]["token_hash"] not in token  # hash is not the secret


def test_malformed_tokens_validate_as_invalid(store: CredentialStore) -> None:
    _, token = store.issue("ci", ["ci:run"])
    cid = store.list()[0]["id"]
    good_secret = token.split("_", 2)[2]
    for bad in (
        "",
        "garbage",
        "otk_noseparator",
        f"bad_{cid}_{good_secret}",  # wrong prefix
        f"otk_unknownid_{good_secret}",  # unknown id
        f"otk_{cid}_",  # empty secret
        f"otk_{cid}_{good_secret}x",  # hash mismatch
    ):
        assert store.validate(bad) is None, bad


# --- 1.1: revocation and rotation -------------------------------------------


def test_revoke_invalidates_immediately(store: CredentialStore, clock: FakeClock) -> None:
    _, token = store.issue("ci", ["ci:run"])
    cid = store.list()[0]["id"]
    assert store.validate(token) is not None

    revoked = store.revoke(cid)
    assert revoked["revoked_at"] == clock()
    assert store.validate(token) is None  # same process, no restart
    assert store.list()[0]["revoked_at"] == clock()

    store.revoke(cid)  # second revoke keeps the original timestamp
    assert store.list()[0]["revoked_at"] == clock()


def test_rotate_keeps_identity_and_swaps_the_secret(store: CredentialStore, clock: FakeClock) -> None:
    _, old_token = store.issue("ci", ["ci:run"], subject="ci-bot")
    created = store.list()[0]

    rotated, new_token = store.rotate(created["id"])
    assert new_token != old_token
    for field in ("id", "name", "subject", "scopes", "created_at"):
        assert rotated[field] == created[field], field

    assert store.validate(new_token) is not None
    assert store.validate(old_token) is None  # old secret no longer matches the hash


# --- 1.1: expiry, unknown ids/scopes, list hygiene --------------------------


def test_expired_credentials_validate_as_invalid(store: CredentialStore, clock: FakeClock) -> None:
    _, token = store.issue("ci", ["ci:run"], expires_at=clock() + 10)
    assert store.validate(token) is not None

    clock.advance(10)  # boundary: expires_at <= now counts as expired
    assert store.validate(token) is None

    _, open_ended = store.issue("ci", ["ci:run"])  # no expiry never expires
    clock.advance(10_000_000)
    assert store.validate(open_ended) is not None


def test_unknown_ids_and_scopes_raise(store: CredentialStore) -> None:
    with pytest.raises(UnknownCredential):
        store.revoke("nosuchid")
    with pytest.raises(UnknownCredential):
        store.rotate("nosuchid")
    with pytest.raises(UnknownScope):
        store.issue("root", ["admin"])
    with pytest.raises(UnknownScope):
        store.issue("ci", ["ci:run", "not-a-scope"])
    assert store.list() == []  # rejected before any write


def test_list_returns_metadata_only(store: CredentialStore) -> None:
    _, token = store.issue("ci", ["ci:run"])
    _, _, secret = token.split("_", 2)

    listed = store.list()
    assert len(listed) == 1
    assert "token_hash" not in listed[0]
    serialized = json.dumps(listed)
    assert token not in serialized
    assert secret not in serialized


# --- 1.1: cross-process reload ----------------------------------------------


def test_fresh_sync_sees_writes_from_another_store(tmp_path, clock) -> None:
    path = tmp_path / "credentials.json"
    reader = CredentialStore(path, clock=clock)
    assert reader.list() == []  # absent store reads as empty

    writer = CredentialStore(path, clock=clock)
    _, first = writer.issue("seed", ["ci:run"])
    assert reader.validate(first) is not None  # re-read every operation, never told

    _, second = writer.issue("ci", ["artifacts:read"])
    assert reader.validate(second) is not None
    assert reader.validate(first) is not None  # seed entry survives the reload


# --- store location wiring ---------------------------------------------------


def test_store_location_derives_from_the_store_root_and_honors_the_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Behavior change (add-durable-control-plane-state D1): the default is
    root-derived ``control-plane/credentials.json`` (``OFFTAKE_PROJECT_DIR``
    no longer shifts it); the env override still wins as a full location."""
    monkeypatch.delenv(STORE_ENV, raising=False)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
    assert store_location() == tmp_path / "control-plane" / "credentials.json"

    monkeypatch.setenv(STORE_ENV, str(tmp_path / "custom.json"))
    assert store_location() == tmp_path / "custom.json"
    assert default_store().path == tmp_path / "custom.json"

    monkeypatch.setenv(STORE_ENV, "s3://state/control-plane/credentials.json")
    assert store_location() == "s3://state/control-plane/credentials.json"


# --- 3.3: restart survival, both backends -----------------------------------


@pytest.mark.parametrize("backend", ["fs", "s3"])
def test_credentials_survive_process_replacement(
    tmp_path, clock: FakeClock, fake_s3, backend: str
) -> None:
    location = (
        str(tmp_path / "credentials.json") if backend == "fs" else "s3://state/control-plane/credentials.json"
    )
    writer = CredentialStore(location, clock=clock)
    created, token = writer.issue("ci", ["ci:run"], subject="ci-bot")

    # Replacement process: a new instance against the same location.
    reader = CredentialStore(location, clock=clock)
    assert reader.list() == [created]
    validated = reader.validate(token)
    assert validated is not None
    assert validated["id"] == created["id"]
    assert validated["subject"] == "ci-bot"
    assert validated["scopes"] == ["ci:run"]


# --- 5.1: legacy copy-up (D5) -----------------------------------------------

LEGACY_ENTRY = {
    "id": "abc1234",
    "name": "ci",
    "subject": "ci-bot",
    "scopes": ["ci:run"],
    "token_hash": "0" * 64,
    "created_at": 1.0,
    "expires_at": None,
    "revoked_at": None,
    "last_used_at": 1.0,
}


def _write_legacy(tmp_path, monkeypatch: pytest.MonkeyPatch, payload: str) -> Path:
    """The old code default at its call-time location (``$OFFTAKE_PROJECT_DIR``)."""
    project = tmp_path / "project"
    monkeypatch.setenv(PROJECT_DIR_ENV, str(project))
    legacy = project / ".offtake" / "credentials.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(payload)
    return legacy


def test_import_legacy_copies_preexisting_local_data_into_an_empty_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.delenv(STORE_ENV, raising=False)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "state"))
    _write_legacy(tmp_path, monkeypatch, json.dumps({"abc1234": LEGACY_ENTRY}))

    assert import_legacy() is True

    stored = json.loads((tmp_path / "state" / "control-plane" / "credentials.json").read_text())
    assert stored == {"abc1234": LEGACY_ENTRY}
    (entry,) = CredentialStore(store_location()).list()
    assert entry["id"] == "abc1234"
    assert entry["scopes"] == ["ci:run"]
    assert "token_hash" not in entry  # still metadata-only after the copy


def test_import_legacy_never_overwrites_an_existing_store_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv(STORE_ENV, str(tmp_path / "state" / "credentials.json"))
    created, _ = CredentialStore(store_location()).issue("fresh", ["artifacts:read"])
    _write_legacy(tmp_path, monkeypatch, json.dumps({"abc1234": LEGACY_ENTRY}))

    assert import_legacy() is False

    (entry,) = CredentialStore(store_location()).list()
    assert entry["id"] == created["id"]  # the store's own entry, untouched


def test_import_legacy_second_start_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "state"))
    _write_legacy(tmp_path, monkeypatch, json.dumps({"abc1234": LEGACY_ENTRY}))

    assert import_legacy() is True
    assert import_legacy() is False  # second boot: the key is present now

    stored = json.loads((tmp_path / "state" / "control-plane" / "credentials.json").read_text())
    assert stored == {"abc1234": LEGACY_ENTRY}


def test_import_legacy_warns_and_skips_a_corrupt_legacy_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "state"))
    _write_legacy(tmp_path, monkeypatch, "{not json at all")
    assert import_legacy() is False  # never crash boot, never import garbage

    _write_legacy(tmp_path, monkeypatch, json.dumps(["not", "an", "object"]))
    assert import_legacy() is False

    assert not (tmp_path / "state" / "control-plane" / "credentials.json").exists()


def test_import_legacy_propagates_store_write_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "state"))
    _write_legacy(tmp_path, monkeypatch, json.dumps({"abc1234": LEGACY_ENTRY}))

    def boom(src, dst) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        import_legacy()


# --- 7.3: two-process revoke vs. validate (add-ha-control-plane) ------------


def test_revoke_survives_a_concurrent_validate_write_from_another_process(
    shared_root, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    """B's ``last_used_at`` write rides a precondition on the version it read:
    a revoke landing on A can never be clobbered back to live, and the revoked
    token fails validation through either process from the next call on."""
    monkeypatch.delenv(STORE_ENV, raising=False)  # root-derived: one shared record
    store = CredentialStore(store_location(), clock=clock)
    created, token = store.issue("ci", ["ci:run"])

    # B validates in a tight loop, signaling after its first validate-write so
    # the revoke lands while it is mid-loop — the exact overlap under test.
    sentinel = tmp_path / "validating"
    child_script = (
        "import json, time\n"
        "from offtake.credentials import CredentialStore, store_location\n"
        "store = CredentialStore(store_location())\n"
        "armed = False\n"
        "for _ in range(3000):\n"
        "    if store.validate(" + repr(token) + ") is None:\n"
        "        break\n"
        "    if not armed:\n"
        "        open(" + repr(str(sentinel)) + ", 'w').close()\n"
        "        armed = True\n"
        "    time.sleep(0.001)\n"
        "print(json.dumps('done'))\n"
    )
    revoke_errors: list[BaseException] = []

    def revoke() -> None:
        try:
            deadline = time.monotonic() + 30
            while not sentinel.exists() and time.monotonic() < deadline:
                time.sleep(0.001)
            store.revoke(created["id"])
        except BaseException as exc:  # noqa: BLE001 — the assertion is the point
            revoke_errors.append(exc)

    thread = threading.Thread(target=revoke)
    thread.start()
    run_in_process(child_script)
    thread.join()

    assert revoke_errors == []
    (entry,) = store.list()
    assert entry["revoked_at"] == clock()  # the revoke survived every validate-write on B
    assert store.validate(token) is None  # immediate through process A
    check_other = (
        "import json\n"
        "from offtake.credentials import CredentialStore, store_location\n"
        "valid = CredentialStore(store_location()).validate(" + repr(token) + ") is not None\n"
        "print(json.dumps({'valid': valid}))\n"
    )
    other_process = run_in_process(check_other)
    assert other_process == {"valid": False}  # immediate through process B

    # The other direction: B revokes, A sees it on its very next call.
    created2, token2 = store.issue("bot", ["agent:read"])
    revoke_on_b = (
        "import json\n"
        "from offtake.credentials import CredentialStore, store_location\n"
        "entry = CredentialStore(store_location()).revoke(" + repr(created2["id"]) + ")\n"
        "print(json.dumps({'revoked_at': entry['revoked_at']}))\n"
    )
    revoked_on_b = run_in_process(revoke_on_b)
    assert revoked_on_b["revoked_at"] is not None
    assert store.validate(token2) is None


