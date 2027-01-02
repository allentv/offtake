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

import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import artifacts
from .artifacts import ArtifactStoreError, is_s3_uri, join_location, s3_split

__all__ = [
    "AlreadyExists",
    "ConditionalWriteUnsupported",
    "CorruptDocument",
    "PreconditionFailed",
    "UpdateConflict",
    "create_if_absent",
    "delete",
    "get",
    "get_with_version",
    "list_keys",
    "location",
    "put",
    "read_bytes",
    "update",
    "update_if",
    "verify_conditional_writes",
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


def _canonical(document: dict[str, Any]) -> bytes:
    """Canonical JSON bytes — sorted, compact; both backends store the same form."""
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def put(root: Path | str, key: str, document: dict[str, Any]) -> str:
    """Persist one JSON object — canonical bytes, atomic on both backends."""
    return write_bytes(root, key, _canonical(document))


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
    Conditional-write sidecar locks (``*.lock``) are coordination
    artifacts, never records, and are excluded on both backends.
    """
    if key_prefix:
        _key_parts(key_prefix)
    if is_s3_uri(str(root)):
        bucket, prefix = s3_split(str(root))
        base = prefix.rstrip("/")
        # Join without introducing a leading slash: a bucket-root store
        # (base "") plus a key prefix must list Prefix="approvals/", never
        # "/approvals/" — which matches nothing while get/put succeed.
        tail = key_prefix.strip("/")
        full = "/".join(part for part in (base, tail) if part)
        listing_prefix = f"{full}/" if full else ""
        uri = f"s3://{bucket}/{listing_prefix}" if listing_prefix else f"s3://{bucket}/"
        contents, _ = artifacts.list_objects(uri)
        # Keys answer root-relative on both backends: strip the root's own
        # prefix, not the queried one, so a caller's keys are interchangeable.
        cut = len(base) + 1 if base else 0
        return sorted(
            key
            for item in contents
            if (key := item["Key"][cut:]).startswith(key_prefix) and not key.endswith(".lock")
        )
    base_path = Path(root) / key_prefix if key_prefix else Path(root)
    if not base_path.is_dir():
        return []  # fresh store: nothing staged or recorded yet
    root_path = Path(root)
    return sorted(
        path.relative_to(root_path).as_posix()
        for path in base_path.rglob("*")
        if path.is_file() and not path.name.endswith(".lock")
    )


# --- conditional writes (add-ha-control-plane D1) ---------------------------
#
# One write discipline replaces every process-local lock over shared
# records: create-if-absent for coordination keys (leases, sequence
# positions) and version-matched update for read-modify-write (approvals,
# roles, credentials, counters). Unreachable still raises (D6); a failed
# precondition is its own outcome, never a silent overwrite.


class AlreadyExists(Exception):
    """``create_if_absent`` lost the race: the key is already there."""


class PreconditionFailed(Exception):
    """``update_if`` found a version other than the one the writer read."""


class UpdateConflict(Exception):
    """``update`` exhausted its bounded retries without a clean write."""


class ConditionalWriteUnsupported(RuntimeError):
    """The backend ignored a conditional header — boot must refuse (D1)."""


PROBE_KEY = "control-plane/conditional-write-probe.json"


def get_with_version(root: Path | str, key: str) -> tuple[dict[str, Any], str] | None:
    """The JSON object at ``key`` plus its opaque write version; None when absent.

    The version is exactly what the backend's precondition expects: the
    content hash on the filesystem, the object's ETag on ``s3://``.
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
        raw = response["Body"].read()
        version = str(response["ETag"])
    else:
        try:
            raw = Path(target).read_bytes()
        except FileNotFoundError:
            return None
        version = hashlib.sha256(raw).hexdigest()
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise CorruptDocument(f"{key} is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise CorruptDocument(f"{key} is not a JSON object")
    return document, version


def create_if_absent(root: Path | str, key: str, document: dict[str, Any]) -> str:
    """Write ``document`` only when ``key`` is absent; else :class:`AlreadyExists`.

    Filesystem: a fully-written temp file linked into place, so the key
    appears atomically and complete and link semantics decide the winner.
    ``s3://``: ``PutObject`` with ``If-None-Match: *``.
    """
    payload = _canonical(document)
    target = location(root, key)
    if is_s3_uri(str(target)):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, object_key = s3_split(str(target))
        try:
            artifacts._s3_client().put_object(
                Bucket=bucket, Key=object_key, Body=payload, IfNoneMatch="*"
            )
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("PreconditionFailed", "412"):
                raise AlreadyExists(f"{key} already exists") from exc
            raise ArtifactStoreError(f"cannot write {target}: {exc}") from exc
        except BotoCoreError as exc:
            raise ArtifactStoreError(f"cannot reach object store for {target}: {exc}") from exc
        return str(target)
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        try:
            os.link(tmp, path)  # atomic create: EEXIST decides the winner
        except FileExistsError:
            raise AlreadyExists(f"{key} already exists") from None
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return str(path)


def update_if(root: Path | str, key: str, document: dict[str, Any], expected_version: str) -> str:
    """Write ``document`` only while the record matches ``expected_version``.

    Filesystem: the content-hash check and the atomic replace run under an
    exclusive ``flock`` on a ``<key>.lock`` sidecar, so two processes
    serialize check-and-write. The sidecar is never unlinked — unlinking
    behind a waiter would hand exclusion to a fresh inode. ``s3://``:
    ``PutObject`` with ``If-Match``. A failed precondition raises
    :class:`PreconditionFailed`; store failures raise (D6).
    """
    payload = _canonical(document)
    target = location(root, key)
    if is_s3_uri(str(target)):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, object_key = s3_split(str(target))
        try:
            artifacts._s3_client().put_object(
                Bucket=bucket, Key=object_key, Body=payload, IfMatch=expected_version
            )
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("PreconditionFailed", "412", "NoSuchKey", "404", "NotFound"):
                raise PreconditionFailed(f"{key} changed since it was read") from exc
            raise ArtifactStoreError(f"cannot write {target}: {exc}") from exc
        except BotoCoreError as exc:
            raise ArtifactStoreError(f"cannot reach object store for {target}: {exc}") from exc
        return str(target)
    import fcntl

    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            raise PreconditionFailed(f"{key} is absent") from None
        if hashlib.sha256(current).hexdigest() != expected_version:
            raise PreconditionFailed(f"{key} changed since it was read")
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(lock_fd)  # releases the flock; the sidecar stays (see above)
    return str(path)


def update(
    root: Path | str,
    key: str,
    fn: Callable[[dict[str, Any] | None], dict[str, Any]],
    *,
    retries: int = 5,
) -> dict[str, Any]:
    """Read-modify-write one record through a precondition — the lock replacement.

    ``fn`` sees the current document (None when the key is absent) and
    returns the replacement; exceptions it raises propagate unchanged
    (decision outcomes such as already-decided ride this way, decided on
    the value read *now*). A failed precondition re-reads the persisted
    winner and retries a bounded number of times, then raises
    :class:`UpdateConflict` — no write is ever based on a stale read.
    """
    for _attempt in range(retries):
        found = get_with_version(root, key)
        if found is None:
            document = fn(None)
            try:
                create_if_absent(root, key, document)
            except AlreadyExists:
                continue  # another process created it first — re-read and decide again
            return document
        current, version = found
        document = fn(current)
        try:
            update_if(root, key, document, version)
        except PreconditionFailed:
            continue
        return document
    raise UpdateConflict(f"{key}: no clean write after {retries} attempts")


def verify_conditional_writes(root: Path | str) -> None:
    """Boot probe (D1): refuse to serve a store that ignores preconditions.

    The probe key persists — coordination records are never swept — so a
    restart re-proves support against an existing key: the second
    create-if-absent must find it. Store-unreachable surfaces as its own
    class (``ArtifactStoreError``/``OSError``, which the caller defers);
    only an *ignored* condition names the failing operation and refuses
    the boot.
    """
    probe = {"probe": "conditional-writes"}
    try:
        create_if_absent(root, PROBE_KEY, probe)
    except AlreadyExists:
        pass  # left by an earlier boot — the call below still proves support
    try:
        create_if_absent(root, PROBE_KEY, probe)
    except AlreadyExists:
        pass
    else:
        raise ConditionalWriteUnsupported(
            "store does not honor conditional writes: create_if_absent overwrote an "
            f"existing key ({PROBE_KEY}); upgrade the store backend"
        )
    found = get_with_version(root, PROBE_KEY)
    if found is None:
        raise ArtifactStoreError(f"probe key vanished after a successful write: {PROBE_KEY}")
    _, version = found
    try:
        update_if(root, PROBE_KEY, probe, expected_version=f"{version}-stale")
    except PreconditionFailed:
        return
    raise ConditionalWriteUnsupported(
        "store does not honor conditional writes: update_if accepted a stale version "
        f"({PROBE_KEY}); upgrade the store backend"
    )
