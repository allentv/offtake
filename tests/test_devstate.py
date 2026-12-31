"""Local device state (add-dev-proxy task 4.1): permissions, identity-only content, signing."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from offtake import deviceauth, devstate

# Spec scenario "Local state inspected": none of these may appear as a key
# or field anywhere in the state dir (no tokens, roles, credentials, cookies).
FORBIDDEN_FIELD_SUBSTRINGS = ("token", "role", "password", "secret", "credential", "cookie")


@pytest.fixture()
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dev"
    monkeypatch.setenv(deviceauth.DEV_STATE_DIR_ENV, str(path))
    return path


def _identity_record() -> dict[str, Any]:
    return {
        "device_id": "dev-1",
        "subject": "alice@example.com",
        "endpoint": "http://stack.test",
        "public_key": "-----BEGIN PUBLIC KEY-----\nstub\n-----END PUBLIC KEY-----",
        # Poison fields a careless writer might let through:
        "session_token": "tok",
        "roles": ["admin"],
        "warehouse_credential": "AKIA...",
        "password": "hunter2",
        "cookie": "session=abc",
    }


def _iter_field_names(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, nested in value.items():
            yield str(key).lower()
            yield from _iter_field_names(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _iter_field_names(nested)


def test_state_dir_and_files_are_owner_only_under_a_permissive_umask(state_dir: Path) -> None:
    previous = os.umask(0o000)  # prove the modes come from explicit chmod, not umask
    try:
        devstate.ensure_device()
        devstate.save_identity(_identity_record())
    finally:
        os.umask(previous)
    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((state_dir / devstate.DEVICE_FILE_NAME).stat().st_mode) == 0o600
    assert stat.S_IMODE((state_dir / devstate.IDENTITY_FILE_NAME).stat().st_mode) == 0o600


def test_ensure_device_restores_dir_mode(state_dir: Path) -> None:
    devstate.ensure_device()
    os.chmod(state_dir, 0o777)
    devstate.ensure_device()
    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700


def test_ensure_device_is_stable_across_calls(state_dir: Path) -> None:
    first = devstate.ensure_device()
    second = devstate.ensure_device()
    assert second == first
    # What a fresh invocation reads back from disk is the same record.
    on_disk = json.loads((state_dir / devstate.DEVICE_FILE_NAME).read_text(encoding="utf-8"))
    assert on_disk == first
    assert set(on_disk) == {"device_id", "private_key", "public_key"}


def test_identity_file_holds_exactly_the_four_fields(state_dir: Path) -> None:
    devstate.save_identity(_identity_record())
    on_disk = json.loads((state_dir / devstate.IDENTITY_FILE_NAME).read_text(encoding="utf-8"))
    assert set(on_disk) == set(devstate.IDENTITY_KEYS)  # extras dropped, nothing missing


def test_no_authorization_material_anywhere_in_the_state_dir(state_dir: Path) -> None:
    devstate.ensure_device()
    devstate.save_identity(_identity_record())
    files = {p.name for p in state_dir.rglob("*") if p.is_file()}
    assert files == {devstate.DEVICE_FILE_NAME, devstate.IDENTITY_FILE_NAME}
    for name in files:
        payload = json.loads((state_dir / name).read_text(encoding="utf-8"))
        for field in _iter_field_names(payload):
            assert not any(bad in field for bad in FORBIDDEN_FIELD_SUBSTRINGS), field


def test_load_identity_is_none_when_absent(state_dir: Path) -> None:
    assert devstate.load_identity() is None


def test_corrupt_identity_fails_closed(state_dir: Path) -> None:
    devstate.ensure_device()
    path = state_dir / devstate.IDENTITY_FILE_NAME
    path.write_text("{not json", encoding="utf-8")
    assert devstate.load_identity() is None
    assert devstate.sign_stack_request("GET", "/api/x", None) is None
    path.write_text("[1, 2, 3]", encoding="utf-8")  # valid JSON, wrong shape
    assert devstate.load_identity() is None


def test_sign_stack_request_round_trips_against_the_stored_public_key(state_dir: Path) -> None:
    device = devstate.ensure_device()
    devstate.save_identity(_identity_record())
    body = b'{"select": "tag:daily"}'
    headers = devstate.sign_stack_request("GET", "/api/jobs?limit=10", body)
    assert headers is not None
    verified = deviceauth.verify_request(headers, "GET", "/api/jobs?limit=10", body, device["public_key"])
    assert verified == device["device_id"] == headers[deviceauth.DEVICE_ID_HEADER]


def test_sign_stack_request_is_none_without_identity(state_dir: Path) -> None:
    devstate.ensure_device()
    assert devstate.sign_stack_request("GET", "/api/x", None) is None
