"""Boot migration wiring (add-durable-control-plane-state 5.1).

`webapi.server._migrate_legacy_stores()` is the single call site that
sequences the four per-store copy-up primitives before `rbac.load()` at
control-plane start. The per-store copy-up semantics are unit-tested
beside each store (test_rbac_store, test_device_grants, test_credentials,
test_audit_migration); this file pins the wiring itself: pre-existing
local data lands after a start against an empty store, an existing store
key is never overwritten, a second start changes nothing, and an
unreachable store defers with an error log instead of crashing boot.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from offtake import artifacts, audit, audit_store, credentials, grants, rbac
from offtake.artifacts import ArtifactStoreError
from offtake.webapi import server


@pytest.fixture
def store_root(monkeypatch, tmp_path):
    """An empty filesystem store root with every location override cleared."""
    root = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))
    for env in (rbac.ROLES_FILE_ENV, grants.DEVICES_FILE_ENV, credentials.STORE_ENV):
        monkeypatch.delenv(env, raising=False)
    # No test may migrate the repo's own legacy audit path by accident.
    monkeypatch.setattr(audit_store, "LEGACY_DB", tmp_path / "no-legacy-audit.db")
    return root


def test_boot_migration_copies_legacy_stores_then_never_changes_them_again(
    store_root, monkeypatch, tmp_path
) -> None:
    legacy = tmp_path / "legacy"
    (legacy / ".offtake").mkdir(parents=True)
    (legacy / "roles.json").write_text(json.dumps({"amy": "admin"}))
    (legacy / "devices.json").write_text(json.dumps({"dev-1": {"device_id": "dev-1"}}))
    (legacy / ".offtake" / "credentials.json").write_text(json.dumps({"c1": {"id": "c1"}}))

    monkeypatch.setattr(rbac, "LEGACY_ROLES_FILE", legacy / "roles.json")
    monkeypatch.setattr(grants, "LEGACY_DEVICES_FILE", legacy / "devices.json")
    monkeypatch.setenv(credentials.PROJECT_DIR_ENV, str(legacy))

    server._migrate_legacy_stores()  # "a start against an empty store"

    assert documents_for(store_root) == {
        rbac.ROLES_KEY: {"amy": "admin"},
        grants.DEVICES_KEY: {"dev-1": {"device_id": "dev-1"}},
        credentials.STORE_KEY: {"c1": {"id": "c1"}},
    }

    # A later mutation diverges the store from the legacy file, and the
    # legacy file itself changes underneath — neither re-triggers copy-up.
    rbac.set_role("sam", "viewer")
    (legacy / "roles.json").write_text(json.dumps({"eve": "admin"}))
    server._migrate_legacy_stores()  # "a second start changes nothing"

    migrated = documents_for(store_root)
    assert migrated[rbac.ROLES_KEY] == {"amy": "admin", "sam": "viewer"}  # never overwritten
    assert migrated[grants.DEVICES_KEY] == {"dev-1": {"device_id": "dev-1"}}
    assert migrated[credentials.STORE_KEY] == {"c1": {"id": "c1"}}


def documents_for(root) -> dict[str, Any]:
    from offtake import documents

    migrated: dict[str, Any] = {}
    for key in (rbac.ROLES_KEY, grants.DEVICES_KEY, credentials.STORE_KEY):
        document = documents.get(root, key)
        if document is not None:
            migrated[key] = document
    return migrated


def test_boot_migration_invokes_every_store_and_survives_an_unreachable_store(
    monkeypatch, caplog
) -> None:
    attempted: list[str] = []

    def refuse(store_name: str):
        def _raise() -> bool:
            attempted.append(store_name)
            raise ArtifactStoreError("cannot reach object store")

        return _raise

    monkeypatch.setattr(rbac, "import_legacy", refuse("roles"))
    monkeypatch.setattr(grants, "import_legacy", refuse("devices"))
    monkeypatch.setattr(credentials, "import_legacy", refuse("credentials"))
    monkeypatch.setattr(audit, "bootstrap_legacy", refuse("audit"))

    server._migrate_legacy_stores()  # must defer, never raise (boot stays up)

    assert attempted == ["roles", "devices", "credentials", "audit"]
    assert caplog.text.count("migration skipped (store unreachable)") == 4
