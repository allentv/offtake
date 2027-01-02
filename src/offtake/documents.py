"""Dual-backend document store for operational state (add-durable-control-plane-state D2).

One JSON document (or raw bytes) per key under the configured store root —
``$OFFTAKE_ARTIFACTS_ROOT``, a filesystem path or an ``s3://`` prefix.
Scheme dispatch lives here, once: filesystem writes land via temp-file +
``os.replace`` (readers never observe a partial record) and ``s3://``
writes are a single ``put_object`` — the discipline every operational
state store shares, so the divergence that left approvals, roles,
credentials, and audit on pod-local paths cannot recur (design D2).

Failure vocabulary (design D6 — unreachable is not empty):

- absent key          → ``None`` / ``False``: a clean miss, callers keep
                        their existing 404/empty behavior
- unreachable store   → raises: :class:`artifacts.ArtifactStoreError`
                        (``s3://`` connectivity/credentials) or ``OSError``
                        (filesystem read/write failures) — callers let it
                        propagate so the app maps it to the 503
                        ``store_unavailable`` envelope
- present, not JSON   → raises :class:`CorruptDocument`; each caller owns
                        its corrupt-content policy (the role store fails
                        closed to empty, the approval list skips the row)
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import artifacts
from .artifacts import ArtifactStoreError, is_s3_uri, join_location, s3_split

__all__ = [
    "CorruptDocument",
    "delete",
    "get",
    "list_keys",
    "location",
    "put",
    "read_bytes",
    "write_bytes",
]


class CorruptDocument(ValueError):
    """The key exists but its bytes are not a JSON object."""


def _key_parts(key: str) -> list[str]:
    """Split a key into safe segments — one root-relative path, no traversal."""
    if not key or key.startswith("/") or "\x00" in key:
        raise ValueError(f"unsafe store key: {key!r}")
    parts = key.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe store key: {key!r}")
    return parts


def location(root: Path | str, key: str) -> Path | str:
    """``<root>/<key>`` for a filesystem root or an ``s3://`` prefix."""
    return join_location(root, *_key_parts(key))


# --- bytes primitives (the scheme dispatch) ---------------------------------


def read_bytes(root: Path | str, key: str) -> bytes | None:
    """Raw bytes at ``<root>/<key>``; None when absent.

    Store failures raise (``ArtifactStoreError`` for ``s3://``,
    ``OSError`` for the filesystem) — an unreachable store is never a
    silent miss (D6).
    """
    target = location(root, key)
    if is_s3_uri(str(target)):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, object_key = s3_split(str(target))
        try:
            response = artifacts._s3_client().get_object(Bucket=bucket, Key=object_key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return None
            raise ArtifactStoreError(f"cannot read {target}: {exc}") from exc
        except BotoCoreError as exc:
            raise ArtifactStoreError(f"cannot reach object store for {target}: {exc}") from exc
        return response["Body"].read()
    try:
        return Path(target).read_bytes()
    except FileNotFoundError:
        return None
    # PermissionError / NotADirectoryError etc. propagate as OSError.


def write_bytes(root: Path | str, key: str, data: bytes) -> str:
    """Persist bytes at ``<root>/<key>`` — atomic local replace, one s3 put.

    Filesystem writes land 0600 (``mkstemp``), umask-independent: the
    documents this serves (credentials, device grants) are identity
    material. Returns the location written (path or s3 URI).
    """
    target = location(root, key)
    if is_s3_uri(str(target)):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, object_key = s3_split(str(target))
        try:
            artifacts._s3_client().put_object(Bucket=bucket, Key=object_key, Body=data)
        except ClientError as exc:
            raise ArtifactStoreError(f"cannot write {target}: {exc}") from exc
        except BotoCoreError as exc:
            raise ArtifactStoreError(f"cannot reach object store for {target}: {exc}") from exc
        return str(target)
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return str(path)


# --- JSON document API -------------------------------------------------------


def get(root: Path | str, key: str) -> dict[str, Any] | None:
    """The JSON object at ``<root>/<key>``; None when absent.

    :class:`CorruptDocument` for content that is not a JSON object — each
    caller decides whether corrupt reads as empty (role store) or is
    skipped (approval list); connectivity failures never take that path.
    """
    raw = read_bytes(root, key)
    if raw is None:
        return None
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise CorruptDocument(f"{key} is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise CorruptDocument(f"{key} is not a JSON object")
    return document


def put(root: Path | str, key: str, document: dict[str, Any]) -> str:
    """Persist one JSON object — canonical bytes, atomic on both backends."""
    payload = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return write_bytes(root, key, payload)


def delete(root: Path | str, key: str) -> bool:
    """Remove ``<root>/<key>``; True when it existed, False on a clean miss.

    Store failures raise (D6). The ``s3://`` form checks existence first
    so the answer means the same thing on both backends.
    """
    target = location(root, key)
    if is_s3_uri(str(target)):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, object_key = s3_split(str(target))
        client = artifacts._s3_client()
        # S3 deletion is idempotent (a miss still succeeds), so existence
        # is checked first — the way the filesystem form answers it.
        try:
            client.head_object(Bucket=bucket, Key=object_key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise ArtifactStoreError(f"cannot read {target}: {exc}") from exc
        except BotoCoreError as exc:
            raise ArtifactStoreError(f"cannot reach object store for {target}: {exc}") from exc
        try:
            client.delete_object(Bucket=bucket, Key=object_key)
        except ClientError as exc:
            raise ArtifactStoreError(f"cannot delete {target}: {exc}") from exc
        except BotoCoreError as exc:
            raise ArtifactStoreError(f"cannot reach object store for {target}: {exc}") from exc
        return True
    try:
        Path(target).unlink()
    except FileNotFoundError:
        return False
    return True


def list_keys(root: Path | str, key_prefix: str = "") -> list[str]:
    """Every root-relative key under ``key_prefix``, sorted.

    ``key_prefix=""`` lists the whole root. Empty when nothing is there
    (fresh store); store failures raise (D6). Filesystem and ``s3://``
    roots answer with identical keys, so a caller's prefix works on both.
    """
    if key_prefix:
        _key_parts(key_prefix)
    if is_s3_uri(str(root)):
        bucket, prefix = s3_split(str(root))
        base = prefix.rstrip("/")
        full = f"{base}/{key_prefix.strip('/')}" if key_prefix.strip("/") else base
        listing_prefix = f"{full}/" if full else ""
        uri = f"s3://{bucket}/{listing_prefix}" if listing_prefix else f"s3://{bucket}/"
        contents, _ = artifacts.list_objects(uri)
        # Keys answer root-relative on both backends: strip the root's own
        # prefix, not the queried one, so a caller's keys are interchangeable.
        cut = len(base) + 1 if base else 0
        return sorted(
            item["Key"][cut:] for item in contents if item["Key"][cut:].startswith(key_prefix)
        )
    base_path = Path(root) / key_prefix if key_prefix else Path(root)
    if not base_path.is_dir():
        return []  # fresh store: nothing staged or recorded yet
    root_path = Path(root)
    return sorted(
        path.relative_to(root_path).as_posix()
        for path in base_path.rglob("*")
        if path.is_file()
    )
