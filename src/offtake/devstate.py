"""Local device state for the dev proxy (add-dev-proxy D1/D2, task 4.1).

Identity material only, owner-only on disk: one keypair file and one
identity record under a 0700 state dir — never tokens, roles, or
warehouse/Airflow credentials (spec: "The proxy holds identity only,
never authorization material"). Writes are atomic (temp file +
``os.replace``), the same discipline as the approvals/credentials
stores; every file lands 0600 regardless of umask.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from . import deviceauth

DEVICE_FILE_NAME = "device.json"  # {device_id, private_key, public_key} — the key file
IDENTITY_FILE_NAME = "identity.json"  # {device_id, subject, endpoint, public_key}

# The identity record's exact key set; save_identity keeps nothing else.
IDENTITY_KEYS = ("device_id", "subject", "endpoint", "public_key")
_DEVICE_KEYS = ("device_id", "private_key", "public_key")


def _read_json(path: Path) -> dict[str, Any] | None:
    """File → mapping; absent, unreadable, or corrupt reads as None (fail closed)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_json(path: Path, record: dict[str, Any]) -> None:
    """Atomic replace, dir 0700 + file 0600 — explicit chmod makes both umask-proof."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, sort_keys=True, indent=2)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _load_device() -> dict[str, Any] | None:
    """The key file as stored, or None when absent or malformed (fail closed)."""
    record = _read_json(deviceauth.dev_state_dir() / DEVICE_FILE_NAME)
    if record is None or not all(isinstance(record.get(key), str) and record[key] for key in _DEVICE_KEYS):
        return None
    return record


def ensure_device() -> dict[str, Any]:
    """The device keypair file, created on first use and stable afterwards.

    The state dir is created 0700 and chmod'ed on every call (mkdir's mode
    applies only at creation, so the chmod keeps an inherited-writable dir
    honest). A corrupt key file is regenerated — the old grant then fails
    verification server-side and the fix is a re-login, never silent reuse.
    """
    state_dir = deviceauth.dev_state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    existing = _load_device()
    if existing is not None:
        return existing
    private_pem, public_pem = deviceauth.generate_keypair()
    record: dict[str, Any] = {
        "device_id": uuid.uuid4().hex,
        "private_key": private_pem,
        "public_key": public_pem,
    }
    _write_json(state_dir / DEVICE_FILE_NAME, record)
    return record


def load_identity() -> dict[str, Any] | None:
    """The stored identity record, or None when absent or corrupt (fail closed)."""
    return _read_json(deviceauth.dev_state_dir() / IDENTITY_FILE_NAME)


def save_identity(record: dict[str, Any]) -> None:
    """Persist exactly the four identity fields; anything else is dropped."""
    cleaned = {key: record[key] for key in IDENTITY_KEYS if key in record}
    _write_json(deviceauth.dev_state_dir() / IDENTITY_FILE_NAME, cleaned)


def sign_stack_request(method: str, target: str, body: bytes | None) -> dict[str, str] | None:
    """The auth headers for one stack-bound request, or None when not logged in.

    Both files are read fresh on every call (revocation/rotation safety —
    nothing is cached): no identity means no signature, and an unreadable
    key file also means no signature rather than a freshly generated key
    the server has never seen a grant for.
    """
    if load_identity() is None:
        return None
    device = _load_device()
    if device is None:
        return None
    return deviceauth.sign_request(method, target, body, device["device_id"], device["private_key"])
