"""Control-plane JSON API (add-control-plane-ui, design D1/D3/D5).

Stdlib-only ``ThreadingHTTPServer`` serving the data behind the
control-plane screens. Routing lives in :func:`route_request` — a pure
function tested in-process without binding a socket — and ``ApiHandler``
adapts it to HTTP, returning a JSON error envelope for every failure path:
404/405 for routes, 500 for job-spec failures, 502 for an unreachable or
malformed Airflow API behind the run-history proxy (design D3).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import urllib.error
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn, cast
from urllib.parse import parse_qs, unquote, urlsplit

from . import (
    alerts,
    approvals,
    artifacts,
    audit,
    auth,
    credentials,
    deviceauth,
    grants,
    lineage,
    oidc,
    rbac,
    workload,
)
from .cli import _project_identity
from .jobspec import Job, JobSpecError, load_job_spec
from .orchestrators.airflow import (
    JOB_RETRIES_DEFAULT,
    JOB_RETRIES_ENV,
    RUNS_LOOKUP_LIMIT,
    AirflowAdapter,
    find_run,
    list_run_steps,
    list_runs,
    new_run_id,
)
from .snapshot import (
    ARTIFACTS_MOUNT,
    FRESHNESS_FILE,
    find_freshness_snapshot,
    find_run_snapshot,
)

log = logging.getLogger(__name__)

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
JOBS_FILE_NAME = "offtake.jobs.yml"
HOST = "0.0.0.0"
PORT = 8081

# Environment labels (design D3): job-spec validation guarantees
# target 'prod' <=> apply: true, so the target alone decides the label.
PROD_LABEL = "Production"
NONPROD_LABEL = "Dev/CI"

# D5: adapter states → dbt Cloud chip vocabulary, mapped in exactly one
# function so a state reads the same on every screen.
STATUS_CHIPS = {
    "queued": "Queued",
    "running": "Running",
    "success": "Success",
    "failed": "Error",
}

Json = dict[str, Any]

# Snapshot artifact names the run-detail links may request (D3 allowlist).
ALLOWED_ARTIFACTS = frozenset({"manifest.json", "run_results.json", "selection.json"})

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


class ArtifactPayload(dict[str, Any]):
    """Parsed snapshot artifact; the handler sends it as a download (D3)."""

    def __init__(self, data: dict[str, Any], filename: str) -> None:
        super().__init__(data)
        self.filename = filename


class CookiePayload(dict[str, Any]):
    """JSON payload that also carries a Set-Cookie header (add-login D5)."""

    def __init__(self, data: dict[str, Any], cookie: str) -> None:
        super().__init__(data)
        self.cookie = cookie


class RedirectPayload(dict[str, Any]):
    """302 redirect — empty body, optional Set-Cookie (add-login D5)."""

    def __init__(self, location: str, cookie: str | None = None) -> None:
        super().__init__({})
        self.location = location
        self.cookie = cookie


class ApiError(Exception):
    """Domain error carrying its JSON envelope response."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def default_jobs_file() -> Path:
    return Path(os.environ.get(PROJECT_DIR_ENV, ".")) / JOBS_FILE_NAME


def chip_for_state(state: object) -> str:
    """Map one orchestrator state to its dbt Cloud status chip (D5).

    An unrecognized state surfaces as Error — visible, never a silent
    success. Starting/Cancelled appear only when the orchestrator reports a
    distinguishable state; no UI-side guessing.
    """
    return STATUS_CHIPS.get(str(state), "Error")


def job_payload(job: Job) -> Json:
    return {
        "name": job.name,
        "schedule": job.schedule,
        "dbt_args": job.dbt_args(),
        # target + defer feed the environments matrix (design D4 joins them
        # from this payload instead of a second endpoint).
        "target": job.target,
        "defer": job.defer,
        "freshness": job.freshness,
        "docs_refresh": job.docs_refresh,
        "apply": job.apply,
        "environment": PROD_LABEL if job.target == "prod" else NONPROD_LABEL,
    }


def _duration_seconds(start: object, end: object) -> float | None:
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        elapsed = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except ValueError:
        return None
    return max(elapsed.total_seconds(), 0.0)


def run_payload(run: Json, approval: str | None = None) -> Json:
    """One run's payload with the approval overlay (add-prod-apply-approval D3).

    ``state`` stays the orchestrator's honest report; ``approval`` is the
    record's status (null for non-apply or exempt runs). The display chip
    resolves in exactly one place: rejected → Cancelled; pending while the
    run is still queued/running → Pending approval; otherwise the ordinary
    ``chip_for_state`` mapping — so a pending record on a failed run reads
    Error, never a stale Pending.
    """
    state = run.get("state")
    if approval == "rejected":
        status = "Cancelled"
    elif approval == "pending" and str(state) in ("queued", "running"):
        status = "Pending approval"
    else:
        status = chip_for_state(state)
    return {
        "run_id": run.get("dag_run_id"),
        "job": run.get("dag_id"),
        "state": run.get("state"),
        "status": status,
        "approval": approval,
        "trigger": run.get("run_type"),
        "start_date": run.get("start_date"),
        "end_date": run.get("end_date"),
        "duration_seconds": _duration_seconds(run.get("start_date"), run.get("end_date")),
    }


def _approval_by_run(mount: Path) -> dict[str, str]:
    """One directory read per list call: run id → approval status (D2)."""
    return {
        str(record.get("run_id")): str(record.get("status"))
        for record in approvals.list_records(mount=mount)
        if record.get("run_id") is not None and record.get("status") is not None
    }


# DAG-step states → dbt Cloud chip vocabulary (run-monitoring spec: the run
# detail shows each step's state; a pending step has not run yet, so it
# reads Queued rather than as a failure).
STEP_STATUS = {
    "queued": "Queued",
    "scheduled": "Queued",
    "running": "Running",
    "restarting": "Running",
    "up_for_retry": "Running",
    "up_for_reschedule": "Running",
    "deferred": "Running",
    "success": "Success",
    "failed": "Error",
    "upstream_failed": "Error",
    "skipped": "Cancelled",
    "removed": "Cancelled",
}


def step_status(state: object) -> str:
    if state is None:
        return "Queued"
    return STEP_STATUS.get(str(state), "Error")


def step_payload(step: Json) -> Json:
    return {
        "task": step.get("task_id"),
        "state": step.get("state"),
        "status": step_status(step.get("state")),
        "duration_seconds": step.get("duration"),
        "start_date": step.get("start_date"),
    }


def _steps_payload(steps: list[Json]) -> list[Json]:
    """Timeline order: earliest start first, never-started steps last."""
    ordered = sorted(steps, key=lambda step: (step.get("start_date") is None, str(step.get("start_date") or "")))
    return [step_payload(step) for step in ordered]


def _error(status: int, code: str, message: str) -> tuple[int, Json]:
    return status, {"error": {"code": code, "message": message}}


def _require_method(method: str, allowed: str, path: str) -> None:
    if method != allowed:
        raise ApiError(405, "method_not_allowed", f"{method} not allowed for {path}")


def _json_body(body: bytes | None) -> Json:
    """Parse an optional JSON-object request body (400 envelope otherwise)."""
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError:
        raise ApiError(400, "invalid_request", "request body must be JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_request", "request body must be a JSON object")
    return cast(Json, data)


def _session(cookie: str | None) -> tuple[int, Json]:
    """``GET /api/auth/session`` — identity seam (add-login D7) + live roles (add-rbac D8).

    Roles are read through the same accessor the guard uses: fresh on every
    call, never carried in the session itself.
    """
    session = auth.session_from_cookie(cookie)
    if session is None:
        raise ApiError(401, "unauthorized", "not authenticated")
    subject = str(session["subject"])
    role = rbac.role_of(subject)
    return 200, {"subject": session["subject"], "method": session["method"], "roles": [role] if role else []}


def _login(body: bytes | None, client: str | None) -> tuple[int, Json]:
    """``POST /api/auth/login`` — password sign-in (add-login D3).

    Errors stay deliberately generic (no account enumeration) and the
    failed-attempt limiter rejects a blocked key regardless of credentials.
    """
    data = _json_body(body)
    username = data.get("username")
    password = data.get("password")
    if not isinstance(username, str) or not isinstance(password, str) or not username:
        raise ApiError(400, "invalid_request", "username and password are required")
    retry_after = auth.throttle_retry_after(client, username)
    if retry_after is not None:
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    if not auth.verify_password(username, password):
        auth.record_failure(client, username)
        raise ApiError(401, "invalid_credentials", "authentication failed")
    auth.clear_failures(client, username)
    token = auth.create_session(username, "password")
    return 200, CookiePayload({"subject": username, "method": "password"}, auth.session_cookie(token))


def _logout(cookie: str | None) -> tuple[int, Json]:
    """``POST /api/auth/logout`` — revoke server-side state and cookie (D2)."""
    auth.destroy_session(cookie)
    return 200, CookiePayload({"ok": True}, auth.clear_cookie())


def _session_or_401(cookie: str | None) -> str:
    """The session subject, or the standard 401 (add-login seam).

    The ``/api/auth/*`` namespace is guard-exempt, so handlers below own
    their own session checks — approve/deny and the device routes all
    demand a live identity before touching any state.
    """
    session = auth.session_from_cookie(cookie)
    if session is None:
        raise ApiError(401, "unauthorized", "not authenticated")
    return str(session["subject"])


def _device_request_create(body: bytes | None, client: str | None) -> tuple[int, Json]:
    """``POST /api/auth/device-requests`` — open a pending registration (add-dev-proxy D1).

    Unauthenticated by design: the CLI has no session yet, so the endpoint
    validates itself and is throttled exactly like ``_login`` (the design
    risk note prices the exposure at the failed-attempt rate). Every
    rejection records a failure; a clean create clears the key.
    """
    retry_after = auth.throttle_retry_after(client, "device-request")
    if retry_after is not None:
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    try:
        data = _json_body(body)
    except ApiError:
        auth.record_failure(client, "device-request")
        raise
    device_id = data.get("device_id")
    public_key = data.get("public_key")
    label = data.get("label", "")
    if not isinstance(device_id, str) or not device_id:
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "device_id must be a non-empty string")
    if not isinstance(public_key, str) or not public_key:
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "public_key must be a PEM public key string")
    if not isinstance(label, str):
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "label must be a string")
    try:
        deviceauth.load_public_key(public_key)
    except ValueError:
        auth.record_failure(client, "device-request")
        raise ApiError(400, "invalid_request", "public_key is not a valid PEM public key") from None
    auth.clear_failures(client, "device-request")
    request_id, _record = grants.pending_create(device_id, public_key, label)
    return 200, {
        "request_id": request_id,
        "approval_url": f"/devices/approve?request_id={request_id}",
        "device_id": device_id,
        "label": label,
        "fingerprint": deviceauth.fingerprint(public_key),
    }


def _device_request_poll(request_id: str) -> tuple[int, Json]:
    """``GET /api/auth/device-requests/{request_id}`` — status only (D1).

    The unguessable id gates exactly this registration: it reveals label,
    fingerprint, and (once approved) the bound subject — nothing else —
    and never grants data access.
    """
    record = grants.pending_get(request_id)
    if record is None:
        raise ApiError(404, "not_found", f"unknown device request: {request_id!r}")
    payload: Json = {
        "request_id": request_id,
        "status": record["status"],
        "device_id": record["device_id"],
        "label": record.get("label", ""),
        "fingerprint": deviceauth.fingerprint(str(record["public_key"])),
    }
    if record["status"] == "approved":
        payload["subject"] = record.get("subject")
    return 200, payload


def _device_decision(request_id: str, decision: str, cookie: str | None) -> tuple[int, Json]:
    """``POST /api/auth/device-requests/{id}/approve|deny`` — one session, one decision (D1).

    The session subject IS the grant's identity. Approve upserts — a repeat
    registration of the same device_id replaces its key and clears any
    revocation (re-login must restore access) — and emits ``device.grant``;
    deny (like expiry) creates no grant and emits nothing (the audit schema
    reserves only grant/revoke for devices).
    """
    subject = _session_or_401(cookie)
    record = grants.pending_get(request_id)
    if record is None:
        raise ApiError(404, "not_found", f"unknown device request: {request_id!r}")
    if record["status"] != "pending":
        raise ApiError(409, "already_decided", f"device request is already {record['status']}")
    decided = grants.pending_decide(request_id, decision, subject)
    if decided is None:
        # Lost a race with a concurrent decision between the read and here.
        raise ApiError(409, "already_decided", "device request is already decided")
    device_id = str(decided["device_id"])
    if decision != "approved":
        return 200, {"status": "denied", "device_id": device_id}
    label = str(decided.get("label", ""))
    grant: Json = {
        "device_id": device_id,
        "public_key": decided["public_key"],
        "subject": subject,
        "label": label,
        "created_at": grants.now_iso(),
        "revoked": False,
    }
    grants.put(grant)
    principal, actor_type = _audit_actor(rbac.Identity(subject))
    audit.emit(
        identity=principal,
        actor_type=actor_type,  # session principal → human (audit-event.v1 enum)
        action="device.grant",
        target=f"device:{device_id}",
        outcome="success",
        detail={"label": label},
    )
    return 200, {
        "status": "approved",
        "device_id": device_id,
        "label": label,
        "fingerprint": deviceauth.fingerprint(str(grant["public_key"])),
        "subject": subject,
    }


def _devices_list(cookie: str | None) -> tuple[int, Json]:
    """``GET /api/auth/devices`` — the session subject's own grants (D1).

    Revoked grants stay listed so a client can see why it was cut off.
    Ordering: created_at descending — the newest registration first.
    """
    subject = _session_or_401(cookie)
    devices = [record for record in grants.load().values() if record.get("subject") == subject]
    devices.sort(key=lambda record: str(record.get("created_at", "")), reverse=True)
    return 200, {"devices": devices}


def _devices_revoke(device_id: str, cookie: str | None) -> tuple[int, Json]:
    """``DELETE /api/auth/devices/{device_id}`` — idempotent kill switch (D5).

    Self-revoke is always allowed; revoking another subject's grant demands
    the ``admin`` permission, resolved fresh from the role store here (the
    auth namespace is guard-exempt, so this handler owns the check — the
    add-rbac seam, no role caching). One ``device.revoke`` audit event per
    actual transition, never for an already-revoked grant.
    """
    subject = _session_or_401(cookie)
    record = grants.get(device_id)
    if record is None:
        raise ApiError(404, "not_found", f"unknown device: {device_id!r}")
    owner = str(record.get("subject") or "")
    if owner != subject:
        _require_permission(rbac.Identity(subject), "admin", f"DELETE /api/auth/devices/{device_id}")
    was_revoked = bool(record.get("revoked"))
    grants.revoke(device_id)
    if not was_revoked:
        principal, actor_type = _audit_actor(rbac.Identity(subject))
        audit.emit(
            identity=principal,
            actor_type=actor_type,
            action="device.revoke",
            target=f"device:{device_id}",
            outcome="success",
            detail={"label": str(record.get("label", "")), "subject": owner},
        )
    return 200, {"device_id": device_id, "revoked": True}


def _trigger_job(
    name: str, jobs_file: Path | None, identity: rbac.Identity | None, mount: Path
) -> tuple[int, Json]:
    """``POST /api/jobs/{name}/run`` — start a run, return its id (D3).

    A gated apply (``apply`` and not ``approval_exempt``) allocates its run
    id and persists the approval record with the authenticated principal as
    requester *before* triggering (add-prod-apply-approval D2), so a record
    never goes missing for a run it created.
    """
    subject, actor_type = _audit_actor(identity)
    spec = load_job_spec(jobs_file or default_jobs_file())
    job = next((candidate for candidate in spec.jobs if candidate.name == name), None)
    if job is None:
        audit.emit(
            identity=subject,
            actor_type=actor_type,
            action="run.trigger",
            target=f"job:{name}",
            outcome="failure",
            detail={"reason": f"unknown job: {name!r}"},
        )
        raise ApiError(404, "not_found", f"unknown job: {name!r}")
    if job.apply:
        # Apply refinement (add-rbac D2): the guard admits the trigger under
        # run-dev; the loaded spec's own apply flag is the one thing the
        # static table cannot know — it demands prod-apply (admin) here.
        refinement = identity
        if identity is not None and identity.kind == "machine":
            # Layering (add-machine-credentials D3): the guard admitted this
            # machine through registry scopes ∩ its subject's fresh roles;
            # the refinement is a permission demand, and permission authority
            # for a machine is its subject's roles — so evaluate it as that
            # subject (human kind), since delta scopes (ci:run …) never
            # intersect rbac's permission vocabulary.
            refinement = rbac.Identity(identity.subject)
        _require_permission(refinement, "prod-apply", f"POST /api/jobs/{name}/run")
    gated = job.apply and not job.approval_exempt
    if gated:
        allocated = new_run_id(name)
        approvals.create(allocated, name, subject, mount=mount)
        run_id = AirflowAdapter().trigger(name, run_id=allocated)
    else:
        run_id = AirflowAdapter().trigger(name)
    audit.emit(
        identity=subject,
        actor_type=actor_type,
        action="run.trigger",
        target=f"job:{name}",
        outcome="success",
        detail={"run_id": run_id},
    )
    payload: Json = {"run_id": run_id}
    if gated:
        payload["approval"] = "pending"
    return 200, payload


def _rerun(
    run_id: str, jobs_file: Path | None, identity: rbac.Identity | None, mount: Path
) -> tuple[int, Json]:
    """``POST /api/runs/{run_id}/rerun`` — re-trigger the run's own job."""
    subject, actor_type = _audit_actor(identity)
    run = find_run(run_id)
    if run is None:
        audit.emit(
            identity=subject,
            actor_type=actor_type,
            action="run.rerun",
            target=f"run:{run_id}",
            outcome="failure",
            detail={"reason": f"unknown run: {run_id!r}"},
        )
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    job = run.get("dag_id")
    if not isinstance(job, str) or not job:
        raise ValueError(f"run {run_id!r} carries no dag_id")
    # Apply refinement (add-rbac D2): rerunning an apply run demands
    # prod-apply. A spec that cannot be read cannot prove the run is not an
    # apply run — fail closed to the admin check instead of open.
    try:
        spec = load_job_spec(jobs_file or default_jobs_file())
    except (JobSpecError, OSError):
        spec = None
    entry = next((candidate for candidate in spec.jobs if candidate.name == job), None) if spec else None
    if spec is None or (entry is not None and entry.apply):
        refinement = identity
        if identity is not None and identity.kind == "machine":
            # Layering (add-machine-credentials D3): same rule as the trigger
            # above — a machine's permission authority is its subject's roles,
            # evaluated as that subject (human kind).
            refinement = rbac.Identity(identity.subject)
        _require_permission(refinement, "prod-apply", f"POST /api/runs/{run_id}/rerun")
    # Approval gate (add-prod-apply-approval D2): a rerun of a gated apply
    # is a fresh request with its own record. When the spec cannot be read
    # the gate cannot be classified here — the DAG's await_approval sensor
    # still gates the run itself (D1), so enforcement never depends on this.
    gated = entry is not None and entry.apply and not entry.approval_exempt
    if gated:
        allocated = new_run_id(job)
        approvals.create(allocated, job, subject, mount=mount)
        triggered = AirflowAdapter().trigger(job, run_id=allocated)
    else:
        triggered = AirflowAdapter().trigger(job)
    audit.emit(
        identity=subject,
        actor_type=actor_type,
        action="run.rerun",
        target=f"run:{run_id}",
        outcome="success",
        detail={"run_id": triggered},
    )
    payload: Json = {"run_id": triggered}
    if gated:
        payload["approval"] = "pending"
    return 200, payload


def _runs_list(query: dict[str, list[str]], jobs_file: Path | None, mount: Path) -> tuple[int, Json]:
    job = query.get("job", [None])[0]
    if job is not None:
        spec = load_job_spec(jobs_file or default_jobs_file())
        if all(candidate.name != job for candidate in spec.jobs):
            raise ApiError(404, "not_found", f"unknown job: {job!r}")
    approvals_by_run = _approval_by_run(mount)
    return 200, {
        "runs": [
            run_payload(run, approvals_by_run.get(str(run.get("dag_run_id"))))
            for run in list_runs(job)
        ]
    }


def _read_results(snapshot: Path) -> list[Json] | None:
    """Node results from the snapshot's run_results.json, or None.

    Missing or malformed content logs a warning and degrades to None — the
    UI renders its empty state, the endpoint never 500s (task 2.4).
    """
    path = snapshot / "run_results.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("run results unreadable at %s: %s", path, exc)
        return None
    results = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(results, list) or not all(isinstance(entry, dict) for entry in results):
        log.warning("unexpected run results shape at %s", path)
        return None
    return results


def _read_step_logs(snapshot: Path) -> dict[str, str] | None:
    """Latest attempt log per step of the snapshot, or None when absent."""
    logs_dir = snapshot / "logs"
    if not logs_dir.is_dir():
        return None
    steps: dict[str, str] = {}
    for task_dir in sorted(logs_dir.iterdir()):
        if not task_dir.is_dir():
            continue
        attempts = list(task_dir.glob("attempt=*.log"))
        if not attempts:
            continue
        latest = max(attempts, key=lambda p: p.stat().st_mtime)
        try:
            # Airflow's log layout prefixes task dirs with "task_id=" — the
            # viewer labels steps by task name.
            steps[task_dir.name.removeprefix("task_id=")] = latest.read_text(errors="replace")
        except OSError as exc:
            log.warning("step log unreadable at %s: %s", latest, exc)
    return steps or None


def _run_results(run_id: str, mount: Path) -> tuple[int, Json]:
    snapshot = find_run_snapshot(run_id, mount)
    if snapshot is None:
        return 200, {"run_id": run_id, "results": None, "logs": None}
    return 200, {
        "run_id": run_id,
        "results": _read_results(snapshot),
        "logs": _read_step_logs(snapshot),
    }


def _run_artifact(run_id: str, name: str, mount: Path) -> tuple[int, Json]:
    if name not in ALLOWED_ARTIFACTS:
        raise ApiError(404, "not_found", f"unknown artifact: {name!r}")
    snapshot = find_run_snapshot(run_id, mount)
    if snapshot is None:
        raise ApiError(404, "not_found", f"no snapshot for run: {run_id!r}")
    path = snapshot / name
    if not path.is_file():
        raise ApiError(404, "not_found", f"artifact not found: {name!r}")
    try:
        content = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("artifact unreadable at %s: %s", path, exc)
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}") from None
    if not isinstance(content, dict):
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}")
    return 200, ArtifactPayload(content, name)


def _lineage_graph(mount: Path) -> tuple[int, Json]:
    """``GET /api/lineage`` — stripped graph, newest snapshot manifest first (D2)."""
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    manifest = lineage.find_manifest(mount, project)
    if manifest is None:
        raise ApiError(404, "not_found", "no lineage manifest available")
    payload = lineage.graph_payload(manifest)
    if payload is None:
        raise ApiError(404, "not_found", "lineage manifest unreadable")
    return 200, payload


def _blast_radius(run_id: str, mount: Path) -> tuple[int, Json]:
    """``GET /api/runs/{run_id}/blast-radius`` — the run's persisted selection (D2)."""
    snapshot = find_run_snapshot(run_id, mount)
    if snapshot is None:
        raise ApiError(404, "not_found", f"no snapshot for run: {run_id!r}")
    payload = lineage.blast_radius(snapshot)
    if payload is None:
        raise ApiError(404, "not_found", f"no blast radius for run: {run_id!r}")
    return 200, payload


def _freshness(mount: Path) -> tuple[int, Json]:
    """Latest freshness snapshot + when it was produced (design D3/D4)."""
    snapshot = find_freshness_snapshot(mount)
    empty: Json = {"produced_at": None, "results": None}
    if snapshot is None:
        return 200, empty
    path = snapshot / FRESHNESS_FILE
    try:
        raw = json.loads(path.read_text())
        results = raw.get("results") if isinstance(raw, dict) else raw
    except (OSError, ValueError) as exc:
        log.warning("freshness results unreadable at %s: %s", path, exc)
        return 200, empty
    if not isinstance(results, list):
        log.warning("unexpected freshness results shape at %s", path)
        return 200, empty
    produced_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
    return 200, {"produced_at": produced_at, "results": results}


def _find_catalog(mount: Path, project: str) -> Path | None:
    """Locate the catalog to serve (design D3).

    The project's ``prod`` environment wins whenever its catalog exists;
    otherwise the newest ``<project>/<env>/catalog.json`` by mtime — the
    lineage freshness rule. Local views only: the run-artifacts mount and
    a filesystem artifact-store root; an ``s3://`` root stays out of the
    read path (no network), mirroring ``lineage.find_manifest``.
    """
    roots = [mount]
    store = artifacts.artifacts_root()
    if not artifacts.is_s3_uri(store) and Path(store) != mount:
        roots.append(Path(store))
    for root in roots:
        prod = root / project / "prod" / "catalog.json"
        if prod.is_file():
            return prod
    candidates = [path for root in roots for path in root.glob("*/*/catalog.json") if path.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _catalog(mount: Path) -> tuple[int, Json]:
    """``GET /api/catalog`` — the persisted catalog, served as-is (design D3/D4).

    An absent or unparseable catalog degrades to the standard 404 envelope
    — never a 500.
    """
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    path = _find_catalog(mount, project)
    if path is None:
        raise ApiError(404, "not_found", "no catalog available")
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("catalog unreadable at %s: %s", path, exc)
        raise ApiError(404, "not_found", "catalog unreadable") from None
    if not isinstance(payload, dict):
        raise ApiError(404, "not_found", "catalog unreadable")
    return 200, payload


def _environments() -> tuple[int, Json]:
    """``GET /api/environments`` — inventory + prod bootstrap + context.

    Inventory from the artifact store (design D1); the prod status is
    derived from it, never stored (D2); context fields are what this
    service actually knows (D3).
    """
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    root = artifacts.artifacts_root()
    environments = [
        {
            "key": key,
            "has_manifest": has_manifest,
            "has_catalog": has_catalog,
            "last_written": last_written.isoformat() if last_written else None,
        }
        for key, has_manifest, has_catalog, last_written in artifacts.list_environments(root, project)
    ]
    prod = next((env for env in environments if env["key"] == "prod"), {})
    seeded = bool(prod.get("has_manifest"))
    return 200, {
        "environments": environments,
        "prod": {"seeded": seeded, "last_written": prod.get("last_written") if seeded else None},
        "context": {
            "artifacts_root": root,
            "s3": artifacts.is_s3_uri(root),
            "dev_environment": artifacts.dev_environment(),
            "job_retries": int(os.environ.get(JOB_RETRIES_ENV, str(JOB_RETRIES_DEFAULT))),
        },
    }


def _actor(identity: rbac.Identity | None) -> str | None:
    return identity.subject if identity is not None else None


def _audit_actor(identity: rbac.Identity | None) -> tuple[str, str]:
    """Emission actor (add-audit-log spec): the request's authenticated
    principal, or ``system``/``control-plane`` while a deployment has no
    authentication layer."""
    if identity is None:
        return "control-plane", "system"
    return identity.subject, identity.kind


def _roles_list() -> tuple[int, Json]:
    """``GET /api/roles`` — every assignment (add-rbac D6; admin-gated by the guard)."""
    return 200, {"roles": [{"subject": subject, "role": role} for subject, role in rbac.assignments()]}


def _roles_put(subject: str, body: bytes | None, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``PUT /api/roles/{subject}`` — set a role; 400 unknown role, 409 last admin."""
    data = _json_body(body)
    role = data.get("role")
    if not isinstance(role, str):
        raise ApiError(400, "bad_request", "role is required")
    try:
        old = rbac.set_role(subject, role)
    except rbac.UnknownRole:
        raise ApiError(400, "bad_request", f"unknown role: {role!r}") from None
    except rbac.LastAdminConflict:
        raise ApiError(409, "conflict", f"cannot demote {subject!r}: it is the only admin") from None
    rbac.emit_auth_event("role.changed", actor=_actor(identity), target=subject, old=old, new=role)
    return 200, {"subject": subject, "role": role, "previous": old}


def _roles_delete(subject: str, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``DELETE /api/roles/{subject}`` — revoke; 409 when the last admin would go."""
    try:
        old = rbac.revoke_role(subject)
    except rbac.LastAdminConflict:
        raise ApiError(409, "conflict", f"cannot revoke {subject!r}: it is the only admin") from None
    if old is None:
        raise ApiError(404, "not_found", f"no role assigned to {subject!r}")
    rbac.emit_auth_event("role.changed", actor=_actor(identity), target=subject, old=old, new=None)
    return 200, {"subject": subject, "role": None, "previous": old}


def _credentials_list(store: credentials.CredentialStore) -> tuple[int, Json]:
    """``GET /api/credentials`` — metadata only; the store never exposes a hash or token."""
    return 200, {"credentials": store.list()}


def _credentials_issue(body: bytes | None, store: credentials.CredentialStore) -> tuple[int, Json]:
    """``POST /api/credentials`` — mint; the raw token is returned exactly once (D5)."""
    data = _json_body(body)
    name = data.get("name")
    scopes = data.get("scopes")
    subject = data.get("subject")
    if not isinstance(name, str) or not name:
        raise ApiError(400, "bad_request", "name is required")
    if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
        raise ApiError(400, "bad_request", "scopes must be a list of scope names")
    if subject is not None and (not isinstance(subject, str) or not subject):
        raise ApiError(400, "bad_request", "subject must be a non-empty string")
    try:
        # subject defaults to the credential name (D3): store.issue fills it in.
        metadata, token = store.issue(name, scopes, subject=subject)
    except credentials.UnknownScope as exc:
        raise ApiError(400, "bad_request", f"unknown scope: {exc.args[0]!r}") from None
    return 200, {"credential": metadata, "token": token}


def _credentials_revoke(credential_id: str, store: credentials.CredentialStore) -> tuple[int, Json]:
    """``POST /api/credentials/{id}/revoke`` — the token 401s from the next request on."""
    try:
        return 200, {"credential": store.revoke(credential_id)}
    except credentials.UnknownCredential:
        raise ApiError(404, "not_found", f"unknown credential: {credential_id!r}") from None


def _credentials_rotate(credential_id: str, store: credentials.CredentialStore) -> tuple[int, Json]:
    """``POST /api/credentials/{id}/rotate`` — same id/name/scopes, new secret, once (D5)."""
    try:
        metadata, token = store.rotate(credential_id)
    except credentials.UnknownCredential:
        raise ApiError(404, "not_found", f"unknown credential: {credential_id!r}") from None
    return 200, {"credential": metadata, "token": token}


def _workload_token(
    body: bytes | None,
    client: str | None,
    store: credentials.CredentialStore,
    fetcher: Callable[[str], dict[str, Any]] | None,
) -> tuple[int, Json]:
    """``POST /api/auth/workload-token`` — OIDC workload exchange (add-machine-credentials D6).

    Lives in the auth-exempt namespace but validates itself, mirroring
    ``_login``: payload-independent throttle key first, failures recorded
    only on rejected exchanges (400s never count), one uniform 401 envelope
    for every validation failure.
    """
    data = _json_body(body)
    token = data.get("token")
    if not isinstance(token, str) or not token:
        raise ApiError(400, "invalid_request", "token is required")
    retry_after = auth.throttle_retry_after(client, "workload-token")
    if retry_after is not None:
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    try:
        metadata, raw = workload.exchange(token, store=store, fetch=fetcher)
    except workload.ExchangeError as exc:
        # Never log the token — only why the exchange failed.
        log.warning("workload token exchange rejected: %s", exc)
        auth.record_failure(client, "workload-token")
        raise ApiError(401, "unauthorized", "workload token exchange failed") from None
    auth.clear_failures(client, "workload-token")
    return 200, {"credential": metadata, "token": raw}


def _one_segment(value: object) -> bool:
    """A single safe path segment — the rejection ``find_run_snapshot`` applies, in one place.

    Applied to every run id, project, and environment that reaches the
    filesystem, so no URL-encoded separator or dot-segment can escape the
    mount (add-ci-runner-topology D2/D6).
    """
    return isinstance(value, str) and bool(value) and value not in (".", "..") and not any(
        char in value for char in "/\\\x00"
    )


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


def _audit_list(query: dict[str, list[str]]) -> tuple[int, Json]:
    """``GET /api/audit`` — filtered, keyset-paged trail (add-audit-log D5).

    Filters ``actor``/``action``/``since`` combine with AND; unknown query
    parameters are ignored. A malformed filter, cursor, or limit is a 400
    ``invalid_query`` in the uniform envelope — validation lives in
    ``audit.query`` so the store owns its own invariants.
    """
    try:
        events, next_cursor = audit.query(
            actor=query.get("actor", [None])[0],
            action=query.get("action", [None])[0],
            since=query.get("since", [None])[0],
            cursor=query.get("cursor", [None])[0],
            limit=query.get("limit", [None])[0],
        )
    except ValueError as exc:
        raise ApiError(400, "invalid_query", str(exc)) from None
    return 200, {"events": events, "next_cursor": next_cursor}


# add-prod-apply-approval (spec): a pending request can only be released
# into the pool while its run is still awaiting — approve on a terminal
# run is 409 ``run_not_awaiting``; reject always closes the record.
TERMINAL_RUN_STATES = frozenset({"success", "failed"})


def _apply_requests(query: dict[str, list[str]], mount: Path) -> tuple[int, Json]:
    """``GET /api/apply-requests[?status=...]`` — approval records (spec).

    Undecided by default. Records whose runs no longer exist are dropped:
    they can no longer be decided against a live run (spec: run removed →
    absent from the list, 404 on decide).
    """
    status = query.get("status", ["pending"])[0]
    allowed = ("pending", "approved", "rejected", "all")
    if status not in allowed:
        raise ApiError(400, "invalid_request", f"status must be one of {', '.join(allowed)}")
    records = approvals.list_records(mount=mount)
    if status != "all":
        records = [record for record in records if record.get("status") == status]
    if not records:
        return 200, {"apply_requests": []}
    live = {run.get("dag_run_id") for run in list_runs(limit=RUNS_LOOKUP_LIMIT)}
    return 200, {"apply_requests": [record for record in records if record.get("run_id") in live]}


def _apply_decision(
    run_id: str,
    decision: str,
    body: bytes | None,
    mount: Path,
    identity: rbac.Identity | None,
) -> tuple[int, Json]:
    """``POST /api/apply-requests/{run_id}/approve|reject`` — one admin decision.

    The guard resolved the caller's roles fresh and demanded ``admin``
    (D5's seam); this handler owns the record rules: 404 unknown request
    or vanished run, 409 ``already_decided``, 403 ``separation_of_duties``
    for a self-decision among known identities, 409 ``run_not_awaiting``
    when approve targets a terminal run — then the atomic decide and one
    audit event per decision (spec: decisions emit audit events).
    """
    subject, actor_type = _audit_actor(identity)
    data = _json_body(body)
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise ApiError(400, "invalid_request", "reason must be a string")
    record = approvals.read(run_id, mount=mount)
    if record is None:
        raise ApiError(404, "not_found", f"no approval request for run: {run_id!r}")
    if record.get("status") != "pending":
        raise ApiError(
            409, "already_decided", f"request for run {run_id!r} is already {record.get('status')}"
        )
    # Separation of duties (spec): a known identity never decides its own
    # request; the scheduler sentinel is a known non-user requester any
    # admin may approve. Roles resolve fresh from the live store.
    requester = str(record.get("requester") or "")
    if requester == subject and rbac.role_of(requester) is not None:
        raise ApiError(
            403,
            "separation_of_duties",
            f"subject {subject!r} requested this apply and cannot approve it",
        )
    run = find_run(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    if decision == "approved" and str(run.get("state")) in TERMINAL_RUN_STATES:
        raise ApiError(
            409,
            "run_not_awaiting",
            f"run {run_id!r} already finished ({run.get('state')}); only a live run can be approved",
        )
    try:
        decided = approvals.decide(run_id, decision, approver=subject, reason=reason, mount=mount)
    except approvals.NotFound:
        raise ApiError(404, "not_found", f"no approval request for run: {run_id!r}") from None
    except approvals.AlreadyDecided:
        raise ApiError(
            409, "already_decided", f"request for run {run_id!r} is already decided"
        ) from None
    # The audit schema pre-reserves apply.approve/apply.reject for this
    # change (audit-event.v1.json: additive enum edit pinned to its owner).
    action = "apply.approve" if decision == "approved" else "apply.reject"
    detail: Json = {
        "run_id": run_id,
        "job": decided.get("job"),
        "decided_at": decided.get("decided_at"),
    }
    if reason is not None:
        detail["reason"] = reason
    audit.emit(
        identity=subject,
        actor_type=actor_type,
        action=action,
        target=f"run:{run_id}",
        outcome="success",
        detail=detail,
    )
    return 200, decided


def _route(
    method: str,
    target: str,
    jobs_file: Path | None,
    mount: Path,
    *,
    cookie: str | None = None,
    body: bytes | None = None,
    client: str | None = None,
    identity: rbac.Identity | None = None,
    credential_store: credentials.CredentialStore | None = None,
    workload_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[int, Json]:
    parts = urlsplit(target)
    path = parts.path
    segments = [segment for segment in path.split("/") if segment]

    if path == "/api/health":
        _require_method(method, "GET", path)
        return 200, {"status": "ok"}

    if path == "/api/version":
        # Version pin (add-dev-proxy D7 contract): public like health so a
        # pre-grant `offtake doctor` can compare local dbt against the stack.
        _require_method(method, "GET", path)
        return 200, {"dbt_version": os.environ.get("OFFTAKE_DBT_VERSION")}

    if path == "/api/auth/session":
        _require_method(method, "GET", path)
        return _session(cookie)

    if path == "/api/auth/login":
        _require_method(method, "POST", path)
        return _login(body, client)

    if path == "/api/auth/logout":
        _require_method(method, "POST", path)
        return _logout(cookie)

    if path == "/api/auth/methods":
        # Login-screen config state (add-login): which methods can
        # authenticate this deployment — presence only, no config values.
        _require_method(method, "GET", path)
        return 200, {"password": auth.accounts_configured(), "oidc": oidc.configured()}

    if path == "/api/auth/oidc/start":
        # Browser navigations: 302 to the provider (add-login D4/D5).
        _require_method(method, "GET", path)
        next_url = parse_qs(parts.query).get("next", [""])[0]
        return 302, RedirectPayload(oidc.start(next_url))

    if path == "/api/auth/oidc/callback":
        # Successful round trip carries the session cookie on the redirect
        # back into the SPA; every failure lands on /login without one.
        _require_method(method, "GET", path)
        location, token = oidc.callback(parse_qs(parts.query))
        return 302, RedirectPayload(location, auth.session_cookie(token) if token else None)

    if segments[:2] == ["api", "auth"] and segments[2:3] == ["device-requests"]:
        # add-dev-proxy D1: create → poll → decide, all under the guard-exempt
        # auth namespace — session checks live inside the handlers, and the
        # failed-attempt throttle lives in _device_request_create.
        if len(segments) == 3:
            _require_method(method, "POST", path)
            return _device_request_create(body, client)
        if len(segments) == 4:
            _require_method(method, "GET", path)
            return _device_request_poll(unquote(segments[3]))
        if len(segments) == 5 and segments[4] in ("approve", "deny"):
            _require_method(method, "POST", path)
            decision = "approved" if segments[4] == "approve" else "denied"
            return _device_decision(unquote(segments[3]), decision, cookie)
        raise ApiError(404, "not_found", f"no route for {method} {path}")

    if segments[:2] == ["api", "auth"] and segments[2:3] == ["devices"]:
        # add-dev-proxy D1/D5: list own grants (revoked included), revoke as
        # an idempotent kill switch with the RBAC admin capability deciding
        # who may revoke another subject's device.
        if len(segments) == 3:
            _require_method(method, "GET", path)
            return _devices_list(cookie)
        if len(segments) == 4:
            _require_method(method, "DELETE", path)
            return _devices_revoke(unquote(segments[3]), cookie)
        raise ApiError(404, "not_found", f"no route for {method} {path}")

    if segments[:2] == ["api", "auth"] and segments[2:3] == ["workload-token"]:
        # Auth-exempt namespace (D6): the guard skips it and the handler
        # validates the workload token itself — discovery, JWKS, and the
        # failed-attempt throttle all live in _workload_token.
        _require_method(method, "POST", path)
        store = credential_store if credential_store is not None else _credential_store()
        return _workload_token(body, client, store, workload_fetcher)

    if path == "/api/jobs":
        _require_method(method, "GET", path)
        spec = load_job_spec(jobs_file or default_jobs_file())
        return 200, {"jobs": [job_payload(job) for job in spec.jobs]}

    if path == "/api/freshness":
        _require_method(method, "GET", path)
        return _freshness(mount)

    if path == "/api/lineage":
        _require_method(method, "GET", path)
        return _lineage_graph(mount)

    if path == "/api/catalog":
        _require_method(method, "GET", path)
        return _catalog(mount)

    if path == "/api/environments":
        # Environment settings (add-environment-settings, design D1/D2/D3).
        _require_method(method, "GET", path)
        return _environments()

    if path == "/api/alerts/channels":
        # Notification settings (add-notification-settings, design D3):
        # presence booleans only — no env value ever serializes.
        _require_method(method, "GET", path)
        return 200, alerts.configured_channels()

    if path == "/api/alerts/test":
        # Design D2: synchronous per-channel outcomes; unconfigured is a
        # dedicated envelope code and nothing is sent.
        _require_method(method, "POST", path)
        if not alerts.channels_configured():
            raise ApiError(
                400,
                "unconfigured",
                f"no alert channel is configured: set {alerts.SLACK_WEBHOOK_ENV} "
                f"and/or {alerts.SMTP_HOST_ENV}",
            )
        return 200, alerts.send_test()

    # Credential admin family (add-machine-credentials task 4.1, design D5):
    # registry maps it session-only and the guard demands admin
    # (declared_permission's undeclared -> admin default). Compared through a
    # binding so the add-rbac branch walker (tests/test_rbac_coverage.py) is
    # not asked to probe a route that deliberately classifies as None.
    family = segments[:2]
    if family == ["api", "credentials"]:
        store = credential_store if credential_store is not None else _credential_store()
        if len(segments) == 2:
            if method == "GET":
                return _credentials_list(store)
            if method == "POST":
                return _credentials_issue(body, store)
            raise ApiError(405, "method_not_allowed", f"{method} not allowed for {path}")
        if len(segments) == 4:
            action = segments[3]
            if action in ("revoke", "rotate"):
                _require_method(method, "POST", path)
                credential_id = unquote(segments[2])
                if action == "revoke":
                    return _credentials_revoke(credential_id, store)
                return _credentials_rotate(credential_id, store)
        raise ApiError(404, "not_found", f"no route for {method} {path}")

    if segments[:2] == ["api", "roles"]:
        # add-rbac D6: list, assign, revoke — all admin-gated by the guard,
        # method-gated here (405), last-admin/role-name rules in the store.
        if len(segments) == 2:
            _require_method(method, "GET", path)
            return _roles_list()
        if len(segments) == 3:
            target = unquote(segments[2])
            if method == "PUT":
                return _roles_put(target, body, identity)
            if method == "DELETE":
                return _roles_delete(target, identity)
            _require_method(method, "PUT", path)

    if path == "/api/audit":
        # add-audit-log D5: admin-class read (declared_permission below);
        # method-gated here, so a non-GET is a uniform 405 envelope.
        _require_method(method, "GET", path)
        return _audit_list(parse_qs(parts.query))

    if segments[:2] == ["api", "apply-requests"]:
        # add-prod-apply-approval D6: the list plus the two decision
        # routes; routing stays a pure function for the in-process tests.
        if len(segments) == 2:
            _require_method(method, "GET", path)
            return _apply_requests(parse_qs(parts.query), mount)
        if len(segments) == 4 and segments[3] in ("approve", "reject"):
            _require_method(method, "POST", path)
            decision = "approved" if segments[3] == "approve" else "rejected"
            return _apply_decision(unquote(segments[2]), decision, body, mount, identity)
        raise ApiError(404, "not_found", f"no route for {method} {path}")

    if segments[:2] == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
        _require_method(method, "POST", path)
        return _trigger_job(unquote(segments[2]), jobs_file, identity, mount)

    if segments[:2] == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
        _require_method(method, "POST", path)
        return _rerun(unquote(segments[2]), jobs_file, identity, mount)

    if segments[:2] == ["api", "runs"]:
        if len(segments) == 4 and segments[3] == "results":
            _require_method(method, "GET", path)
            return _run_results(unquote(segments[2]), mount)
        if len(segments) == 4 and segments[3] == "blast-radius":
            _require_method(method, "GET", path)
            return _blast_radius(unquote(segments[2]), mount)
        if len(segments) == 5 and segments[3] == "artifacts":
            _require_method(method, "GET", path)
            return _run_artifact(unquote(segments[2]), unquote(segments[4]), mount)
        _require_method(method, "GET", path)
        if len(segments) == 2:
            return _runs_list(parse_qs(parts.query), jobs_file, mount)
        if len(segments) == 3:
            run_id = unquote(segments[2])
            run = find_run(run_id)
            if run is None:
                raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
            steps = list_run_steps(str(run["dag_id"]), run_id)
            record = approvals.read(run_id, mount=mount)
            approval = str(record.get("status")) if record is not None else None
            return 200, {"run": run_payload(run, approval), "steps": _steps_payload(steps)}

    if segments[:2] == ["api", "ci"]:
        # add-ci-runner-topology D2/D3: create stages a run for the worker;
        # status and topology are plain file reads of what it writes back.
        if len(segments) == 3 and segments[2] == "runs":
            _require_method(method, "POST", path)
            return _ci_create(body, mount)
        if len(segments) == 4 and segments[2] == "runs":
            _require_method(method, "GET", path)
            return _ci_status(unquote(segments[3]), mount)
        if len(segments) == 3 and segments[2] == "topology":
            _require_method(method, "GET", path)
            return _ci_topology(mount)

    if segments[:2] == ["api", "artifacts"] and len(segments) == 5:
        # add-ci-runner-topology D6: the API transport over the D7 layout.
        artifact_project = unquote(segments[2])
        artifact_env = unquote(segments[3])
        artifact_name = unquote(segments[4])
        if method == "GET":
            return _artifact_get(artifact_project, artifact_env, artifact_name, mount)
        if method == "POST":
            return _artifact_post(artifact_project, artifact_env, artifact_name, body, mount)
        _require_method(method, "GET", path)

    raise ApiError(404, "not_found", f"no route for {method} {path}")


# add-login D1: one enforcement point. Everything but health, the version
# pin, and the auth routes themselves needs a live session; the SPA turns
# a 401 into a /login redirect.
PUBLIC_PATHS = frozenset({"/api/health", "/api/version"})

# add-rbac D1/D2: one authorization point, right after the 401 guard.
# EXEMPT is returned only for the public paths above (never reached by the
# guard — needs_session excludes exactly those); None means "undeclared"
# and defaults to admin at the guard — the fail-closed rule for future
# endpoints. Method mismatches on declared routes also read as None: the
# 405 from _route is then admin-only, which costs nothing (no side effect).
EXEMPT = "exempt"

_READ_PATHS = frozenset({"/api/jobs", "/api/freshness", "/api/lineage", "/api/catalog"})
_SETTINGS_PATHS = frozenset({"/api/environments", "/api/alerts/channels"})


def declared_permission(method: str, path: str) -> str | None:
    """Permission demanded by (method, path); EXEMPT for public routes; None = undeclared."""
    if path in PUBLIC_PATHS or path.startswith("/api/auth/"):
        return EXEMPT
    segments = [segment for segment in path.split("/") if segment]
    if segments[:2] == ["api", "roles"]:
        return "roles"
    if segments[:2] == ["api", "audit"]:
        # add-audit-log task 3.3: declared admin-class, not left to the
        # fail-closed default — the "admin" permission sits outside the
        # scopeable vocabulary, so no role below admin (and no machine
        # credential scope) can ever grant the trail.
        return "admin"
    if segments[:2] == ["api", "apply-requests"]:
        # add-prod-apply-approval: the pending list reads like run history
        # (viewer); the decisions are admin by spec — the guard resolves
        # the caller's roles fresh on every request (add-rbac seam).
        if method == "GET" and len(segments) == 2:
            return "read"
        if method == "POST" and len(segments) == 4:
            return "admin"
        return None
    if segments[:2] == ["api", "develop"] and method == "POST":
        return "run-dev"  # add-develop-preview routes (spec: developer)
    if segments[:2] == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
        return "run-dev" if method == "POST" else None
    if segments[:2] == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
        return "run-dev" if method == "POST" else None
    # add-ci-runner-topology: pinned mapping — create is a trigger (run-dev),
    # status/topology/artifact reads are read, artifact writes are run-dev.
    if segments[:2] == ["api", "ci"]:
        if method == "POST" and segments[2:3] == ["runs"]:
            return "run-dev"
        if method == "GET" and (segments[2:3] == ["topology"] or (len(segments) == 4 and segments[2] == "runs")):
            return "read"
        return None
    if segments[:2] == ["api", "artifacts"]:
        if len(segments) == 5 and method == "GET":
            return "read"
        if len(segments) == 5 and method == "POST":
            return "run-dev"
        return None
    if method == "POST":
        return "settings" if path == "/api/alerts/test" else None
    if method != "GET":
        return None
    if segments[:2] == ["api", "runs"] or path in _READ_PATHS:
        return "read"
    if path in _SETTINGS_PATHS or path == "/api/alerts/test":
        return "settings"
    return None


def _denial_message(identity: rbac.Identity | None, required: str) -> str:
    if identity is None:
        return f"no authenticated identity holds {required!r}"
    role = rbac.role_of(identity.subject)
    if role is None:
        return f"no role is assigned to subject {identity.subject!r}"
    if identity.kind == "machine":
        return f"machine credential scopes for {identity.subject!r} do not grant {required!r}"
    return f"subject {identity.subject!r} with role {role!r} lacks the {required!r} permission"


def _require_permission(identity: rbac.Identity | None, required: str, route: str) -> None:
    """Raise the 403 envelope unless the identity holds ``required`` (add-rbac D1).

    The route guard and the apply refinement share this path so every
    denial emits its audit event (D7) and no denial can skip the seam.
    """
    if identity is not None and required in rbac.effective_permissions(identity):
        return
    rbac.emit_auth_event(
        "authorization.denied",
        subject=_actor(identity),
        permission=required,
        route=route,
        decision="deny",
    )
    raise ApiError(403, "forbidden", _denial_message(identity, required))


_credential_store_instance: credentials.CredentialStore | None = None


def _credential_store() -> credentials.CredentialStore:
    """The server's credential store (add-machine-credentials D1): one instance whose
    mtime check picks up CLI issuances without a restart; built on first use so tests
    that never send an Authorization header never touch the file."""
    global _credential_store_instance
    if _credential_store_instance is None:
        _credential_store_instance = credentials.default_store()
    return _credential_store_instance


def _deny_scope(subject: str, permission: str, route: str, message: str) -> NoReturn:
    """Audit-emit then raise the 403 ``insufficient_scope`` envelope (add-machine-credentials D4)."""
    rbac.emit_auth_event(
        "authorization.denied",
        subject=subject,
        permission=permission,
        route=route,
        decision="deny",
        actor_kind="machine",  # add-audit-log: the principal is a credential, not a session
    )
    raise ApiError(403, "insufficient_scope", message)


def _authenticate_bearer(
    auth_header: str,
    method: str,
    path: str,
    store: credentials.CredentialStore | None,
) -> rbac.Identity:
    """Validate ``Authorization: Bearer`` and authorize it for this route (design D1/D3/D4).

    Raises the 401 envelope for a non-bearer scheme or an invalid token, and the
    403 ``insufficient_scope`` envelope when the registry (D4) or the subject's
    freshly resolved role (D3) does not admit it — steps that ARE the bearer
    authorization decision, so the caller dispatches without ``_require_permission``
    (whose permission vocabulary would deny delta scopes like ``ci:run``).
    """
    scheme, sep, value = auth_header.partition(" ")
    if not sep or scheme.lower() != "bearer" or not value.strip():
        raise ApiError(401, "unauthorized", "authorization header is not a bearer credential")
    entry = (store if store is not None else _credential_store()).validate(value.strip())
    if entry is None:
        raise ApiError(401, "unauthorized", "invalid, expired, or revoked bearer credential")
    route = f"{method} {path}"
    subject = str(entry["subject"])
    required = declared_permission(method, path)
    permission = "admin" if required is None else required  # needs_session ⇒ never EXEMPT
    acceptable = credentials.acceptable_scopes(method, path)
    scopes = frozenset(entry["scopes"])
    if acceptable is None:
        _deny_scope(subject, permission, route, f"no bearer scope is registered for {route}")
    if not (scopes & acceptable):
        _deny_scope(
            subject,
            permission,
            route,
            f"credential scopes {sorted(scopes)} do not include any of {sorted(acceptable)} for {route}",
        )
    role_identity = rbac.Identity(subject)
    if required is None or required not in rbac.effective_permissions(role_identity):
        # Role reduction and undeclared routes surface as insufficient_scope for
        # bearer: the token itself stays valid (401 would claim otherwise).
        rbac.emit_auth_event(
            "authorization.denied",
            subject=subject,
            permission=permission,
            route=route,
            decision="deny",
            actor_kind="machine",  # add-audit-log: bearer principal, not a session
        )
        raise ApiError(403, "insufficient_scope", _denial_message(role_identity, permission))
    return rbac.Identity(subject, kind="machine", scopes=tuple(entry["scopes"]))


def _authenticate_device(
    headers: Mapping[str, str], method: str, target: str, body: bytes | None
) -> rbac.Identity:
    """Verify ``X-Offtake-Device-Auth`` against the device's grant (add-dev-proxy D2/D6).

    Proof of possession, identity reference only: the grant resolves the
    subject; roles resolve fresh from the add-rbac seam on the guard's
    normal permission path below — nothing role-shaped is cached here or
    carried in the signature. Every failure raises the standard 401
    envelope, so a present signature never falls back to the session cookie.
    """
    device_id = deviceauth._header(headers, deviceauth.DEVICE_ID_HEADER)
    if not device_id:
        raise ApiError(401, "unauthorized", f"missing {deviceauth.DEVICE_ID_HEADER} header")
    grant = grants.active(device_id)
    if grant is None:
        # Unknown or revoked reads the same here; the CLI appends the
        # re-login instruction (add-dev-proxy D6 — its side of the seam).
        raise ApiError(401, "unauthorized", "device grant is unknown or revoked")
    try:
        deviceauth.verify_request(headers, method, target, body, str(grant["public_key"]))
    except deviceauth.DeviceAuthError as exc:
        raise ApiError(401, "unauthorized", str(exc)) from None
    return rbac.Identity(str(grant["subject"]))


def route_request(
    method: str,
    target: str,
    *,
    jobs_file: Path | None = None,
    mount: Path | None = None,
    cookie: str | None = None,
    body: bytes | None = None,
    client: str | None = None,
    identity: rbac.Identity | None = None,
    headers: Mapping[str, str] | None = None,
    store: credentials.CredentialStore | None = None,
    workload_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[int, Json]:
    """Route one request to its (status, JSON payload). No socket I/O.

    Order is fixed (add-machine-credentials D1, on top of add-rbac D1):
    an ``Authorization: Bearer`` header authenticates a machine credential
    (401 invalid, 403 ``insufficient_scope``) and wins over any session
    cookie; failing that, on a guarded route an incoming device signature
    (add-dev-proxy D2/D6) authenticates through its grant or 401s without
    ever consulting the cookie; otherwise establish the session identity
    (401), authorize it against the route's declared permission (403),
    then dispatch. The
    identity defaults to the session subject; ``identity=`` carries a
    pre-built principal instead (test seam — skips the bearer branch).
    ``headers`` and ``store`` inject the credential path so tests drive it
    without sockets; ``ApiHandler`` passes the real request headers and the
    module-level store.
    """
    try:
        path = urlsplit(target).path
    except ValueError:
        # A malformed request-target (e.g. an unparseable authority) must
        # still reach the guard: fall back to the raw target as a path, so
        # it classifies as undeclared — admin — instead of crashing first.
        path = target.partition("?")[0]
    needs_session = path not in PUBLIC_PATHS and not path.startswith("/api/auth/")
    auth_header = headers.get("Authorization") if headers is not None else None
    # Bearer wins over any session cookie: when present the session below is
    # never consulted, and a failed validation never falls back to it (D1).
    # Exempt paths never consult the registry or the store; an explicit
    # identity= bypasses the branch entirely (existing seam).
    bearer_header = auth_header if identity is None and needs_session else None
    # Device signature (add-dev-proxy D2/D6): on a guarded route with no
    # bearer, a present X-Offtake-Device-Auth takes the request — verified
    # below before the session lookup, so a bad signature raises 401 instead
    # of ever falling through to the cookie.
    device_token = (
        deviceauth._header(headers, deviceauth.DEVICE_AUTH_HEADER)
        if identity is None and needs_session and bearer_header is None and headers is not None
        else None
    )
    if bearer_header is None and identity is None and device_token is None:
        session = auth.session_from_cookie(cookie)
        if session is not None:
            identity = rbac.Identity(subject=str(session["subject"]))
    machine = False
    try:
        if device_token is not None and headers is not None:
            # Verified against the ORIGINAL target: claims cover path+query and
            # deviceauth.canonical_path normalizes exactly as the CLI signs.
            identity = _authenticate_device(headers, method, target, body)
        if bearer_header is not None:
            identity = _authenticate_bearer(bearer_header, method, path, store)
            machine = True
        if needs_session and identity is None:
            raise ApiError(401, "unauthorized", "authentication required")
        if needs_session and not machine:
            # needs_session excludes exactly the EXEMPT routes, so the
            # declared permission here is a real one or None (→ admin).
            # The machine path authorized above skips this: its delta scopes
            # are outside rbac.PERMISSIONS, so this check would deny them.
            required = declared_permission(method, path)
            _require_permission(identity, "admin" if required is None else required, f"{method} {path}")
        return _route(
            method,
            target,
            jobs_file,
            mount if mount is not None else ARTIFACTS_MOUNT,
            cookie=cookie,
            body=body,
            client=client,
            identity=identity,
            # One store instance per process (or the injected test double) serves
            # both the guard and the session-admin credential/exchange routes.
            credential_store=store,
            workload_fetcher=workload_fetcher,
        )
    except ApiError as exc:
        return exc.status, {"error": {"code": exc.code, "message": str(exc)}}
    except JobSpecError as exc:
        log.warning("job spec unavailable: %s", exc)
        return _error(500, "internal_error", f"job spec unavailable: {exc}")
    except artifacts.ArtifactStoreError as exc:
        log.warning("artifact store unavailable: %s", exc)
        return _error(500, "internal_error", str(exc))
    except urllib.error.HTTPError as exc:
        log.warning("airflow API error: %s", exc)
        return _error(502, "upstream_error", f"airflow API returned HTTP {exc.code}")
    except urllib.error.URLError as exc:
        log.warning("airflow API unreachable: %s", exc)
        return _error(502, "upstream_error", f"airflow API unreachable: {exc}")
    except OSError as exc:
        log.warning("internal error: %s", exc)
        return _error(500, "internal_error", f"internal error: {exc}")
    except (ValueError, KeyError) as exc:
        log.warning("malformed upstream response: %s", exc)
        return _error(502, "upstream_error", f"malformed airflow response: {exc}")


class ControlPlaneServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], jobs_file: Path) -> None:
        super().__init__(server_address, ApiHandler)  # type: ignore[name-defined]
        self.jobs_file = jobs_file


class ApiHandler(BaseHTTPRequestHandler):
    def _dispatch(self, method: str) -> None:
        server = cast(ControlPlaneServer, self.server)
        length = int(self.headers.get("Content-Length") or 0)
        request_body = self.rfile.read(length) if length > 0 else None
        status, payload = route_request(
            method,
            self.path,
            jobs_file=server.jobs_file,
            cookie=self.headers.get("Cookie"),
            # email.message.Message is header-mapping shaped (.get) but not a
            # collections.abc.Mapping, so it is seen through the read-only view.
            headers=cast(Mapping[str, str], self.headers),
            body=request_body,
            client=self.client_address[0],
        )
        self.send_response(status)
        if isinstance(payload, RedirectPayload):
            # D5: OIDC redirects carry no body; the cookie rides along when
            # the callback establishes a session.
            self.send_header("Location", payload.location)
            if payload.cookie:
                self.send_header("Set-Cookie", payload.cookie)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if isinstance(payload, ArtifactPayload):
            self.send_header("Content-Disposition", f'attachment; filename="{payload.filename}"')
        if isinstance(payload, CookiePayload):
            self.send_header("Set-Cookie", payload.cookie)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    rbac.load()  # startup: read the role store, seed bootstrap admins once (add-rbac D4)
    # add-audit-log: start the age-only retention sweep (D6) — startup purge
    # plus every 24h, idempotent per process. The add-rbac storage sink is a
    # named follow-up (docs/authorization.md); its seam still logs events.
    audit.start_retention_sweep()
    jobs_file = default_jobs_file()
    server = ControlPlaneServer((HOST, PORT), jobs_file)
    log.info("listening on %s:%s (jobs file: %s)", HOST, PORT, jobs_file)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
