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

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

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


def get_object_text(uri: str) -> str | None:
    """Text body of an ``s3://`` object; None when absent (NoSuchKey).

    Connectivity and credential failures raise
    :class:`ArtifactStoreError` — callers map that to the
    ``store_unavailable`` envelope, never to a silent miss (design D2).
    """
    from botocore.exceptions import BotoCoreError, ClientError

    bucket, key = s3_split(uri)
    try:
        response = _s3_client().get_object(Bucket=bucket, Key=key)
        return response["Body"].read().decode("utf-8", errors="replace")
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise ArtifactStoreError(f"cannot read {uri}: {e}") from e
    except BotoCoreError as e:
        raise ArtifactStoreError(f"cannot reach object store for {uri}: {e}") from e


def list_objects(uri: str, *, delimiter: str | None = None) -> tuple[list[dict], list[str]]:
    """Every ``Contents`` summary and ``CommonPrefix`` under an ``s3://`` prefix.

    Paginates through all ``list_objects_v2`` pages (a runs tree outgrows
    one page); ``delimiter="/"`` yields directory-like prefixes instead of
    deep keys. Failures raise :class:`ArtifactStoreError`.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    bucket, prefix = s3_split(uri)
    client = _s3_client()
    contents: list[dict] = []
    prefixes: list[str] = []
    token: str | None = None
    while True:
        kwargs: dict = {"Bucket": bucket, "Prefix": prefix}
        if delimiter:
            kwargs["Delimiter"] = delimiter
        if token:
            kwargs["ContinuationToken"] = token
        try:
            page = client.list_objects_v2(**kwargs)
        except ClientError as e:
            raise ArtifactStoreError(f"cannot list s3://{bucket}/{prefix}: {e}") from e
        except BotoCoreError as e:
            raise ArtifactStoreError(
                f"cannot reach object store for s3://{bucket}/{prefix}: {e}"
            ) from e
        contents.extend(page.get("Contents", []))
        prefixes.extend(cp["Prefix"] for cp in page.get("CommonPrefixes", []))
        if not page.get("IsTruncated"):
            return contents, prefixes
        token = page.get("NextContinuationToken")
        if not token:
            return contents, prefixes


def object_exists(uri: str) -> bool:
    """True when the ``s3://`` object is present; store failures raise."""
    bucket, key = s3_split(uri)
    return _s3_object_exists(_s3_client(), bucket, key)


def join_location(root: Path | str, *parts: str) -> Path | str:
    """``<root>/<parts>`` for a filesystem path or an ``s3://`` prefix."""
    if is_s3_uri(str(root)):
        return "/".join([str(root).rstrip("/"), *(p.strip("/") for p in parts)])
    return Path(root).joinpath(*parts)


def read_text(location: Path | str) -> str | None:
    """Text at a file location — filesystem path or ``s3://`` object URI.

    None when absent; ``OSError`` for local read failures;
    :class:`ArtifactStoreError` for store connectivity (design D2: the
    network is now part of this read path, and its failures are loud).
    """
    if is_s3_uri(str(location)):
        return get_object_text(str(location))
    path = Path(location)
    if not path.is_file():
        return None
    return path.read_text()


# --- event store (ci/events, design D5) ------------------------------------

EVENTS_SEGMENT = "_events"  # reserved segment: unreachable as a dbt project name


def event_location(root: Path | str, project: str, event_id: str) -> Path | str:
    """``<root>/_events/<project>/<event-id>.json`` — path or s3 URI (D5).

    The id is percent-encoded into exactly one filesystem-safe segment, so
    any sender id (slashes included) stays inside the project directory.
    """
    return join_location(root, EVENTS_SEGMENT, project, f"{quote(event_id, safe='')}.json")


def event_exists(root: Path | str, project: str, event_id: str) -> bool:
    """True when the record exists — the dedupe check; store failures raise."""
    location = event_location(root, project, event_id)
    if is_s3_uri(str(location)):
        return object_exists(str(location))
    return Path(location).is_file()


def write_event(root: Path | str, project: str, event_id: str, record: dict) -> str:
    """Persist one event record — atomic local replace, single s3 put (D5)."""
    location = event_location(root, project, event_id)
    data = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if is_s3_uri(str(location)):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, key = s3_split(str(location))
        try:
            _s3_client().put_object(Bucket=bucket, Key=key, Body=data)
        except (ClientError, BotoCoreError) as e:
            raise ArtifactStoreError(f"cannot write s3://{bucket}/{key}: {e}") from e
        return str(location)
    path = Path(location)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    tmp.write_bytes(data)
    tmp.replace(path)
    return str(location)


def read_event(root: Path | str, project: str, event_id: str) -> dict | None:
    """The stored record; None when absent (a corrupt record is a store failure)."""
    text = read_text(event_location(root, project, event_id))
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError as e:
        raise ArtifactStoreError(f"event record is not JSON: {e}") from e


# --- environment inventory (settings screen, design D1) --------------------


def list_environments(root: str, project: str) -> list[tuple[str, bool, bool, datetime | None]]:
    """Enumerate every environment key under ``<root>/<project>/`` (D7).

    Returns ``(key, has_manifest, has_catalog, last_written)`` per
    environment, sorted by key — the store is the source of truth, not a
    hardcoded ``prod`` + ``dev-*`` guess (design D1). Filesystem roots scan
    the directory tree; ``s3://`` roots issue one listing over the project
    prefix plus one per environment prefix for artifact presence and
    ``LastModified``. Store failures raise :class:`ArtifactStoreError`.
    """
    if is_s3_uri(root):
        return _list_s3_environments(root, project)
    return _list_fs_environments(root, project)


def _list_fs_environments(root: str, project: str) -> list[tuple[str, bool, bool, datetime | None]]:
    project_dir = Path(root) / project
    try:
        with os.scandir(project_dir) as entries:
            env_dirs = sorted(
                entry.path for entry in entries if entry.is_dir() and not entry.name.startswith(".")
            )
    except FileNotFoundError:
        return []  # fresh store: no builds have run yet
    except NotADirectoryError as e:
        raise ArtifactStoreError(f"{project_dir} is not a directory") from e
    except OSError as e:
        raise ArtifactStoreError(f"cannot read {project_dir}: {e}") from e

    environments: list[tuple[str, bool, bool, datetime | None]] = []
    for env_dir in env_dirs:
        has_manifest = has_catalog = False
        newest: float | None = None
        try:
            with os.scandir(env_dir) as entries:
                for entry in entries:
                    if not entry.is_file():
                        continue
                    if entry.name == "manifest.json":
                        has_manifest = True
                    elif entry.name == "catalog.json":
                        has_catalog = True
                    mtime = entry.stat().st_mtime
                    newest = mtime if newest is None or mtime > newest else newest
        except OSError as e:
            raise ArtifactStoreError(f"cannot read {env_dir}: {e}") from e
        last_written = datetime.fromtimestamp(newest, tz=UTC) if newest is not None else None
        environments.append((Path(env_dir).name, has_manifest, has_catalog, last_written))
    return environments


def _s3_list(client, bucket: str, prefix: str, delimiter: str | None = None) -> dict:
    """One ``list_objects_v2`` page, failures mapped to ArtifactStoreError."""
    from botocore.exceptions import BotoCoreError, ClientError

    kwargs: dict[str, str] = {"Bucket": bucket, "Prefix": prefix}
    if delimiter:
        kwargs["Delimiter"] = delimiter
    try:
        return client.list_objects_v2(**kwargs)
    except ClientError as e:
        raise ArtifactStoreError(f"cannot list s3://{bucket}/{prefix}: {e}") from e
    except BotoCoreError as e:
        raise ArtifactStoreError(f"cannot reach object store for s3://{bucket}/{prefix}: {e}") from e


def _list_s3_environments(root: str, project: str) -> list[tuple[str, bool, bool, datetime | None]]:
    bucket, prefix = s3_split(root)
    base = f"{prefix.rstrip('/')}/{project}/" if prefix else f"{project}/"
    client = _s3_client()
    listing = _s3_list(client, bucket, base, delimiter="/")
    env_prefixes = sorted(cp["Prefix"] for cp in listing.get("CommonPrefixes", []))

    environments: list[tuple[str, bool, bool, datetime | None]] = []
    for env_prefix in env_prefixes:
        objects = _s3_list(client, bucket, env_prefix).get("Contents", [])
        has_manifest = any(obj["Key"] == f"{env_prefix}manifest.json" for obj in objects)
        has_catalog = any(obj["Key"] == f"{env_prefix}catalog.json" for obj in objects)
        modified = [obj["LastModified"] for obj in objects if "LastModified" in obj]
        last_written = max(modified) if modified else None
        key = env_prefix[len(base) :].rstrip("/")
        environments.append((key, has_manifest, has_catalog, last_written))
    return environments


# --- state bootstrap (seed-state) ------------------------------------------


def _s3_object_exists(client, bucket: str, key: str) -> bool:
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchKey", "NotFound"):
            return False
        raise ArtifactStoreError(f"cannot read s3://{bucket}/{key}: {e}") from e
    except BotoCoreError as e:
        raise ArtifactStoreError(f"cannot reach object store for s3://{bucket}/{key}: {e}") from e


def seed_manifest(src_file: Path | str, root: str, project: str, env: str, force: bool = False) -> str:
    """Import an external ``manifest.json`` as ``<root>/<project>/<env>`` state.

    Structural validation first — a JSON object carrying
    ``metadata.project_name`` that matches *this* project — then write:
    local roots atomically, s3 roots with a single put. Refuses to replace an
    existing environment manifest unless ``force``. Returns the location
    written (path or s3 URI); raises :class:`ArtifactStoreError` on any
    refusal or failure (the CLI maps it to exit 2).
    """
    src = Path(src_file)
    try:
        data = src.read_bytes()
    except OSError as e:
        raise ArtifactStoreError(f"cannot read {src}: {e}") from e
    try:
        payload = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ArtifactStoreError(f"{src} is not a dbt manifest: invalid JSON ({e})") from e
    if not isinstance(payload, dict):
        raise ArtifactStoreError(f"{src} is not a dbt manifest: expected a JSON object")
    metadata = payload.get("metadata")
    name = metadata.get("project_name") if isinstance(metadata, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise ArtifactStoreError(f"{src} is not a dbt manifest: missing metadata.project_name")
    if name != project:
        raise ArtifactStoreError(
            f"manifest belongs to project {name!r}, not {project!r} — refusing to seed foreign state"
        )

    if is_s3_uri(root):
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, prefix = s3_split(s3_artifact_prefix(root, project, env))
        key = f"{prefix.rstrip('/')}/manifest.json"
        client = _s3_client()
        if not force and _s3_object_exists(client, bucket, key):
            raise ArtifactStoreError(
                f"s3://{bucket}/{key} already exists — pass --force to replace it"
            )
        try:
            client.put_object(Bucket=bucket, Key=key, Body=data)
        except (ClientError, BotoCoreError) as e:
            raise ArtifactStoreError(f"cannot write s3://{bucket}/{key}: {e}") from e
        return f"s3://{bucket}/{key}"

    dest = manifest_path(root, project, env)
    if dest.exists() and not force:
        raise ArtifactStoreError(f"{dest} already exists — pass --force to replace it")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / ".manifest.json.tmp"
    tmp.write_bytes(data)
    tmp.replace(dest)
    return str(dest)
