"""Payload shapes and envelope helpers for the control-plane API (design D1/D3)."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from starlette.responses import Response

from ..jobspec import Job

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
JOBS_FILE_NAME = "offtake.jobs.yml"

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


def to_response(status: int, payload: Json) -> Response:
    """Serialize a handler tuple's payload to HTTP exactly like ``ApiHandler`` did.

    Byte-parity with the stdlib server: stdlib ``json.dumps`` defaults
    (ensure_ascii, default separators), ``application/json; charset=utf-8``,
    redirects with no body, Set-Cookie and Content-Disposition headers
    carried beside the JSON (adopt-fastapi-stack D3).
    """
    if isinstance(payload, RedirectPayload):
        headers = {"location": payload.location}
        if payload.cookie:
            headers["set-cookie"] = payload.cookie
        return Response(status_code=status, headers=headers)
    headers = {"content-type": "application/json; charset=utf-8"}
    if isinstance(payload, ArtifactPayload):
        headers["content-disposition"] = f'attachment; filename="{payload.filename}"'
    if isinstance(payload, CookiePayload):
        headers["set-cookie"] = payload.cookie
    return Response(content=json.dumps(payload).encode("utf-8"), status_code=status, headers=headers)


def envelope(status: int, code: str, message: str) -> Response:
    """The uniform ``{"error": {"code", "message"}}`` envelope as a response."""
    return to_response(status, {"error": {"code": code, "message": message}})
