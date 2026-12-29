"""Artifact store (MVP-SCOPE D7).

Same key layout for local paths and ``s3://`` URIs (RustFS in the compose
stack, or any S3-compatible store):

    <root>/<project>/<env>/manifest.json
    <root>/<project>/<env>/run_results.json
    <root>/<project>/<env>/catalog.json

``root`` = ``$OFFTAKE_ARTIFACTS_ROOT``: a filesystem path (bind mount) or an
``s3://bucket/prefix`` URI. boto3 picks up endpoint/credentials from the
standard AWS env vars (``AWS_ENDPOINT_URL`` points it at RustFS).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from offtake.profiles import DEV_USER_ENV, sanitize_identifier

ARTIFACTS_ROOT_ENV = "OFFTAKE_ARTIFACTS_ROOT"
DEFAULT_ARTIFACTS_ROOT = "volumes/artifacts"
DEV_ENV_PREFIX = "dev-"

_ARTIFACT_FILES = ("manifest.json", "run_results.json", "catalog.json")


class ArtifactStoreError(RuntimeError):
    """Object store unreachable or misconfigured (maps to CLI exit 2)."""


def artifacts_root() -> str:
    return os.environ.get(ARTIFACTS_ROOT_ENV, DEFAULT_ARTIFACTS_ROOT)


# --- environment key (D7 segment) ------------------------------------------


def dev_environment(dev_user: str | None = None) -> str | None:
    """``dev-<sanitized user>`` under an explicit identity, else None.

    The identity is ``$OFFTAKE_DEV_USER`` (design D1) unless passed
    explicitly; an unusable identity raises ``ProfileError`` rather than
    silently sharing a key.
    """
    raw = os.environ.get(DEV_USER_ENV, "") if dev_user is None else dev_user
    user = (raw or "").strip()
    return f"{DEV_ENV_PREFIX}{sanitize_identifier(user)}" if user else None


def environment_key(default: str = "prod", dev_user: str | None = None) -> str:
    """The D7 ``<env>`` segment for this run: ``dev-<user>`` with an identity,
    the unchanged default (``prod``) without one."""
    return dev_environment(dev_user) or default


def is_s3_uri(uri: str) -> bool:
    return str(uri).startswith("s3://")


def s3_split(uri: str) -> tuple[str, str]:
    """``s3://bucket/prefix`` -> ``("bucket", "prefix")``."""
    body = str(uri)[len("s3://") :]
    bucket, _, prefix = body.partition("/")
    if not bucket:
        raise ArtifactStoreError(f"invalid s3 uri (missing bucket): {uri}")
    return bucket, prefix


def s3_artifact_prefix(root: str, project: str, env: str) -> str:
    return f"{str(root).rstrip('/')}/{project}/{env}"


# --- local layout (bind-mount store) --------------------------------------


def artifact_dir(root: Path | str, project: str, env: str) -> Path:
    return Path(root) / project / env


def manifest_path(root: Path | str, project: str, env: str) -> Path:
    return artifact_dir(root, project, env) / "manifest.json"


def run_results_path(root: Path | str, project: str, env: str) -> Path:
    return artifact_dir(root, project, env) / "run_results.json"


# --- s3 operations ---------------------------------------------------------


def _s3_client():
    import boto3

    return boto3.client("s3")


def fetch_manifest(uri: str, dest: Path) -> bool:
    """Download ``manifest.json`` from an ``s3://<bucket>/<prefix>`` into dest.

    Returns False when the object does not exist (cold start — callers fall
    back to a full build). Raises ArtifactStoreError on connectivity or
    credential problems, which callers must surface, not swallow.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    bucket, prefix = s3_split(uri)
    key = f"{prefix.rstrip('/')}/manifest.json" if prefix else "manifest.json"
    dest.mkdir(parents=True, exist_ok=True)
    try:
        _s3_client().download_file(bucket, key, str(dest / "manifest.json"))
        return True
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound"):
            return False
        raise ArtifactStoreError(f"cannot read {uri}: {e}") from e
    except BotoCoreError as e:
        raise ArtifactStoreError(f"cannot reach object store for {uri}: {e}") from e


def ensure_bucket(bucket: str) -> None:
    """Create the bucket if absent (idempotent stack bootstrap).

    A foreign pre-existing bucket passes here but will fail on push with a
    clear access error, which callers surface as exit 2.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        _s3_client().create_bucket(Bucket=bucket)
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            return
        raise ArtifactStoreError(f"cannot create bucket {bucket}: {e}") from e
    except BotoCoreError as e:
        raise ArtifactStoreError(f"cannot reach object store for bucket {bucket}: {e}") from e


def store_run_artifacts(target_dir: Path, root: str, project: str, env: str) -> list[str]:
    """Persist a run's artifacts under ``<root>/<project>/<env>/`` (D7).

    s3 roots go through :func:`upload_artifacts`; filesystem roots (bind-mount
    mode) copy the same files into the layout. Requires ``manifest.json`` —
    :class:`ArtifactStoreError` when the run produced none.
    """
    if is_s3_uri(root):
        return upload_artifacts(target_dir, s3_artifact_prefix(root, project, env))
    if not (target_dir / "manifest.json").exists():
        raise ArtifactStoreError(f"no manifest.json in {target_dir} — run a dbt build first")
    dest = artifact_dir(root, project, env)
    dest.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for name in _ARTIFACT_FILES:
        src = target_dir / name
        if src.exists():
            shutil.copy2(src, dest / name)
            written.append(str(dest / name))
    return written


def upload_artifacts(target_dir: Path, uri: str) -> list[str]:
    """Upload the run's artifacts from ``target_dir`` to an s3 prefix.

    Requires manifest.json; the remaining artifacts (run_results.json,
    catalog.json) are uploaded when present.
    Returns the s3 URIs written.
    """
    from boto3.exceptions import S3UploadFailedError
    from botocore.exceptions import BotoCoreError, ClientError

    if not (target_dir / "manifest.json").exists():
        raise ArtifactStoreError(f"no manifest.json in {target_dir} — run a dbt build first")
    bucket, prefix = s3_split(uri)
    client = _s3_client()
    written: list[str] = []
    for name in _ARTIFACT_FILES:
        src = target_dir / name
        if not src.exists():
            continue
        key = f"{prefix.rstrip('/')}/{name}" if prefix else name
        try:
            client.upload_file(str(src), bucket, key)
        except (ClientError, BotoCoreError, S3UploadFailedError) as e:
            raise ArtifactStoreError(f"cannot write s3://{bucket}/{key}: {e}") from e
        written.append(f"s3://{bucket}/{key}")
    return written
