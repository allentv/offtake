"""add-rbac role store: durable JSON file, fail-closed reads, bootstrap (D3/D4).

The shared conftest seeds a bootstrap admin for routing tests; this module
overrides that fixture so the store's own load/bootstrap rules run here.
"""

from __future__ import annotations

import json
import threading

import pytest

from offtake import rbac


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Isolated store per test; bootstrap off unless a test sets it."""
    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.delenv(rbac.BOOTSTRAP_ADMINS_ENV, raising=False)
    rbac.load()
    rbac._SINKS.clear()


# --- D3: file-backed store --------------------------------------------------


def test_assignments_round_trip_across_reload(tmp_path) -> None:
    rbac.set_role("sam", "developer")
    rbac.set_role("alex", "admin")

    reloaded = rbac.load()  # simulated restart: file → memory

    assert reloaded == {"alex": "admin", "sam": "developer"}
    assert rbac.role_of("sam") == "developer"
    # The file is plain JSON, the documented hand-edit path.
    assert json.loads((tmp_path / "roles.json").read_text()) == {"alex": "admin", "sam": "developer"}


def test_absent_file_is_an_empty_store() -> None:
    assert rbac.roles_file().exists() is False
    assert rbac.load() == {}
    assert rbac.role_of("anyone") is None
    assert rbac.effective_permissions(rbac.Identity("anyone")) == frozenset()


def test_corrupt_file_fails_closed_and_a_mutation_repairs_it() -> None:
    rbac.roles_file().write_text("{not json at all")

    assert rbac.load() == {}  # unreadable → empty → everything gated

    rbac.set_role("ops", "admin")  # write-through replaces the corrupt file
    assert json.loads(rbac.roles_file().read_text()) == {"ops": "admin"}


def test_stored_roles_outside_the_vocabulary_grant_nothing() -> None:
    rbac.roles_file().write_text(json.dumps({"sam": "superuser", "dev": "developer"}))

    rbac.load()

    assert rbac.role_of("sam") is None  # invalid stored value filtered out
    assert rbac.role_of("dev") == "developer"


def test_effective_permissions_follow_the_current_role_freshly() -> None:
    rbac.set_role("sam", "viewer")
    identity = rbac.Identity("sam")
    assert rbac.effective_permissions(identity) == frozenset({"read"})

    rbac.set_role("sam", "developer")

    assert rbac.effective_permissions(identity) == frozenset({"read", "run-dev"})  # next call, no cache


def test_concurrent_reads_and_writes_do_not_raise() -> None:
    rbac.set_role("seed", "admin")
    errors: list[BaseException] = []

    def writer(offset: int) -> None:
        try:
            for i in range(100):
                rbac.set_role(f"s{(offset + i) % 5}", "developer")
        except BaseException as exc:  # noqa: BLE001 — the assertion is the point
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(100):
                rbac.role_of("seed")
                rbac.assignments()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in (0, 50)] + [
        threading.Thread(target=reader) for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert rbac.role_of("seed") == "admin"  # never overwritten: writers touch s0..s4 only


# --- D4: bootstrap seeds only an empty store --------------------------------


def test_bootstrap_seeds_admins_into_an_empty_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(rbac.BOOTSTRAP_ADMINS_ENV, "ops@example, dev ,")

    seeded = rbac.load()

    assert seeded == {"dev": "admin", "ops@example": "admin"}
    assert rbac.role_of("dev") == "admin"
    assert rbac.role_of("anybody-else") is None  # no implicit admin


def test_bootstrap_confers_nothing_on_a_non_empty_store(monkeypatch: pytest.MonkeyPatch) -> None:
    rbac.set_role("sam", "viewer")
    monkeypatch.setenv(rbac.BOOTSTRAP_ADMINS_ENV, "ops")

    rbac.load()  # simulated restart

    assert rbac.role_of("ops") is None
    assert rbac.role_of("sam") == "viewer"


def test_revocation_sticks_across_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(rbac.BOOTSTRAP_ADMINS_ENV, "ops,dev")
    rbac.load()
    rbac.revoke_role("ops")  # dev keeps the deployment administered (D6 guard)

    rbac.load()  # restart with the variable still set

    assert rbac.role_of("ops") is None  # revoked subject does not reappear
    assert rbac.role_of("dev") == "admin"


# --- D6: store-level guard rails --------------------------------------------


def test_unknown_role_is_rejected_before_any_write() -> None:
    rbac.set_role("root", "admin")
    with pytest.raises(rbac.UnknownRole):
        rbac.set_role("root", "superuser")
    assert rbac.role_of("root") == "admin"


def test_last_admin_cannot_be_demoted_or_revoked() -> None:
    rbac.set_role("root", "admin")
    rbac.set_role("sam", "viewer")

    with pytest.raises(rbac.LastAdminConflict):
        rbac.set_role("root", "developer")
    with pytest.raises(rbac.LastAdminConflict):
        rbac.revoke_role("root")

    assert rbac.load() == {"root": "admin", "sam": "viewer"}  # store unchanged

    rbac.set_role("bot", "admin")  # a second admin exists now
    assert rbac.revoke_role("root") == "admin"
    assert rbac.role_of("root") is None


def test_revoking_a_subject_without_a_role_is_a_no_op() -> None:
    assert rbac.revoke_role("ghost") is None
    assert rbac.load() == {}


def test_default_roles_file_is_the_documented_cwd_relative_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(rbac.ROLES_FILE_ENV, raising=False)
    assert rbac.roles_file() == rbac.DEFAULT_ROLES_FILE
