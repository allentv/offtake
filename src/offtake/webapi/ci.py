"""CI runner endpoints: run create/status/topology and artifact transport (D2/D3/D6)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
from datetime import UTC, datetime
from pathlib import Path

from .auth import _one_segment
from .payloads import ApiError, ArtifactPayload, Json, _json_body

log = logging.getLogger(__name__)

# add-ci-runner-topology: CI runs are staged under the shared artifacts mount
# (D2) and the worker's liveness file backs the auto probe (D1/D5).
CI_STATUSES = frozenset({"queued", "running", "passed", "failed", "error"})
# D3: bound on the decoded source archive — 50 MiB, monkeypatched down in tests.
CI_SOURCE_MAX_BYTES = 50 * 1024 * 1024
# D1: worker refresh interval and the freshness window for runner_available.
CI_HEARTBEAT_INTERVAL_S = 10
CI_HEARTBEAT_FRESH_S = 3 * CI_HEARTBEAT_INTERVAL_S
# D6/D7: names the artifact transport endpoint accepts (D7 layout).
API_ARTIFACT_NAMES = frozenset({"manifest.json", "run_results.json", "catalog.json"})


def _ci_create(body: bytes | None, mount: Path) -> tuple[int, Json]:
    """``POST /api/ci/runs`` — validate, then stage run.json + source for the worker (D2/D3).

    Every validation failure raises before anything is written, so an
    invalid create never leaves a run directory behind for the worker to
    claim. Unknown request fields are ignored (vendor invisibility).
    """
    data = _json_body(body)
    if data.get("v") != 1:
        raise ApiError(400, "invalid_request", "unsupported envelope version: expected v: 1")
    pr = data.get("pr")
    if isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0:
        raise ApiError(400, "invalid_request", "pr must be a positive integer")
    command = data.get("command")
    if command not in ("run", "build"):
        raise ApiError(400, "invalid_request", "command must be 'run' or 'build'")
    select = data.get("select")
    if select is not None and (not isinstance(select, str) or not select):
        raise ApiError(400, "invalid_request", "select must be a non-empty string")
    full_refresh = data.get("full_refresh", False)
    if not isinstance(full_refresh, bool):
        raise ApiError(400, "invalid_request", "full_refresh must be a boolean")
    skip_lint = data.get("skip_lint", False)
    if not isinstance(skip_lint, bool):
        raise ApiError(400, "invalid_request", "skip_lint must be a boolean")
    source = data.get("source")
    encoded = source.get("data") if isinstance(source, dict) else None
    if not isinstance(encoded, str) or not encoded:
        raise ApiError(400, "invalid_request", "source.data must be base64-encoded gzip tar data")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ApiError(400, "invalid_request", "source.data is not valid base64") from None
    if len(raw) > CI_SOURCE_MAX_BYTES:
        raise ApiError(413, "payload_too_large", f"decoded source exceeds the {CI_SOURCE_MAX_BYTES}-byte bound")
    if not raw.startswith(b"\x1f\x8b"):
        raise ApiError(400, "invalid_request", "source.data is not gzip-compressed")
    digest = source.get("sha256") if isinstance(source, dict) else None
    if digest is not None and (
        not isinstance(digest, str) or digest.lower() != hashlib.sha256(raw).hexdigest()
    ):
        raise ApiError(400, "invalid_request", "source.sha256 does not match the decoded source")
    # All validation passed — stage the run (D2): source first, then run.json,
    # whose appearance is what the worker polls for.
    run_id = f"ci_{secrets.token_hex(12)}"
    run_dir = mount / "runs" / "ci" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "source.tar.gz").write_bytes(raw)
    schema = f"offtake_ci_{pr}"
    record: Json = {
        "v": 1,
        "run_id": run_id,
        "pr": pr,
        "command": command,
        "select": select,
        "full_refresh": full_refresh,
        "skip_lint": skip_lint,
        "schema": schema,
        "status": "queued",
        "exit_code": None,
        "queued_at": datetime.now(UTC).isoformat(),
        "started_at": None,
        "finished_at": None,
    }
    (run_dir / "run.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return 201, {"v": 1, "run_id": run_id, "pr": pr, "schema": schema, "status": "queued"}


def _ci_status(run_id: str, mount: Path) -> tuple[int, Json]:
    """``GET /api/ci/runs/{run_id}`` — the run record the worker updates in place (D2)."""
    if not _one_segment(run_id):
        raise ApiError(404, "not_found", f"unknown ci run: {run_id!r}")
    path = mount / "runs" / "ci" / run_id / "run.json"
    if not path.is_file():
        raise ApiError(404, "not_found", f"unknown ci run: {run_id!r}")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("ci run record unreadable at %s: %s", path, exc)
        raise ApiError(404, "not_found", f"unreadable ci run: {run_id!r}") from None
    status = record.get("status") if isinstance(record, dict) else None
    if status not in CI_STATUSES:
        raise ApiError(404, "not_found", f"unreadable ci run: {run_id!r}")
    return 200, {
        "v": record.get("v", 1),
        "run_id": run_id,
        "status": status,
        "exit_code": record.get("exit_code"),
        "pr": record.get("pr"),
        "schema": record.get("schema"),
        "queued_at": record.get("queued_at"),
        "started_at": record.get("started_at"),
        "finished_at": record.get("finished_at"),
    }


def _ci_topology(mount: Path) -> tuple[int, Json]:
    """``GET /api/ci/topology`` — worker liveness + last warehouse probe (D1/D5).

    Absent or unreadable heartbeat files read as not-ready — the auto rule
    falls back to local, never to a guessed readiness.
    """
    unavailable: Json = {"runner_available": False, "warehouse_reachable": False, "heartbeat_at": None}
    path = mount / "_ci" / "worker.json"
    if not path.is_file():
        return 200, unavailable
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("worker heartbeat unreadable at %s: %s", path, exc)
        return 200, unavailable
    if not isinstance(record, dict):
        return 200, unavailable
    heartbeat_at = record.get("heartbeat_at")
    fresh = False
    if isinstance(heartbeat_at, str):
        try:
            heartbeat = datetime.fromisoformat(heartbeat_at)
            if heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=UTC)
            fresh = (datetime.now(UTC) - heartbeat).total_seconds() < CI_HEARTBEAT_FRESH_S
        except ValueError:
            fresh = False
    return 200, {
        "runner_available": fresh,
        "warehouse_reachable": bool(record.get("warehouse_reachable")),
        "heartbeat_at": heartbeat_at if isinstance(heartbeat_at, str) else None,
    }


def _artifact_path(project: str, env: str, name: str, mount: Path) -> Path:
    """D7 layout under the injected mount; unknown names and unsafe segments are 404s (D6)."""
    if name not in API_ARTIFACT_NAMES:
        raise ApiError(404, "not_found", f"unknown artifact: {name!r}")
    if not _one_segment(project) or not _one_segment(env):
        raise ApiError(404, "not_found", f"unknown artifact path: {project!r}/{env!r}")
    return mount / project / env / name


def _artifact_get(project: str, env: str, name: str, mount: Path) -> tuple[int, Json]:
    """``GET /api/artifacts/{project}/{env}/{name}`` — serve the stored JSON, 404 envelope when absent (D6)."""
    path = _artifact_path(project, env, name, mount)
    if not path.is_file():
        raise ApiError(404, "not_found", f"artifact not found: {name!r}")
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("artifact unreadable at %s: %s", path, exc)
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}") from None
    if not isinstance(content, dict):
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}")
    return 200, ArtifactPayload(content, name)


def _artifact_post(project: str, env: str, name: str, body: bytes | None, mount: Path) -> tuple[int, Json]:
    """``POST /api/artifacts/{project}/{env}/{name}`` — persist a JSON object under D7 (D6).

    Validation completes before anything is written: a manifest whose
    ``metadata.project_name`` does not match the project is rejected with
    the envelope and the store stays untouched (the CLI's seed rule
    relies on that).
    """
    path = _artifact_path(project, env, name, mount)
    if not body:
        raise ApiError(400, "invalid_request", "request body must be a JSON object")
    data = _json_body(body)  # 400 envelope for any non-object JSON
    if name == "manifest.json":
        metadata = data.get("metadata")
        project_name = metadata.get("project_name") if isinstance(metadata, dict) else None
        if project_name != project:
            raise ApiError(
                400,
                "invalid_request",
                f"manifest metadata.project_name {project_name!r} does not match {project!r}",
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return 200, {"project": project, "env": env, "name": name, "written": True}
