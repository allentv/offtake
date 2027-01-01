"""Job-scaffold routes: validate + templates (add-job-scaffold D1/D3).

Side-effect-free scaffolding endpoints: ``POST /api/jobs/validate`` runs the
same validation deploy runs — over user-submitted text, with the extended
error envelope (``field`` / ``line`` / ``column`` keys are additive, clients
that read only ``code``/``message`` are unaffected) — and
``GET /api/jobs/templates`` serves the literal presets from
:mod:`offtake.jobspec`. Neither touches the repository's job file or the
orchestrator. The request/response models live here rather than in
``models.py`` to keep that file under the repo's 500-line budget (the
develop_routes precedent).
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..jobspec import JOB_TEMPLATES, JobSpecError, parse_job_spec_text
from .models import ERROR_RESPONSES, json_request
from .payloads import ApiError, Json, _json_body, to_response
from .seams import raw_body

__all__ = ["router"]

router = APIRouter(responses=ERROR_RESPONSES)


# --- request/response bodies (documentation only; handlers own the checks) ---


class JobValidateRequest(BaseModel):
    yaml: str


class JobSummary(BaseModel):
    name: str
    schedule: str | None = None
    target: str
    apply: bool


class JobValidateOk(BaseModel):
    valid: Literal[True]
    version: int
    project: str
    jobs: list[JobSummary]


class JobSpecProblem(BaseModel):
    """One validation failure: a message and the path of the offending field."""

    message: str
    field: str | None = None


class JobSpecErrorBody(BaseModel):
    """The uniform envelope body plus D1's additive error context, extended
    with the ordered problem list (reconcile-validation-reporting): every
    violation in document order, while ``message``/``field`` stay on the
    first problem so clients written before the list keep working."""

    code: str
    message: str
    field: str | None = None
    line: int | None = None
    column: int | None = None
    problems: list[JobSpecProblem] | None = None


class JobSpecErrorEnvelope(BaseModel):
    error: JobSpecErrorBody


class JobTemplatesPayload(BaseModel):
    presets: dict[str, str]


# --- handlers -----------------------------------------------------------------


def _error_payload(exc: JobSpecError) -> Json:
    """Map one JobSpecError to its 400 envelope: syntax errors carry
    line/column (``invalid_yaml``), rule violations carry the field path of
    the first problem *and* every problem found, in document order
    (``invalid_job_spec``) — never a 500 (D1: a user's typo is not an
    internal error)."""
    if exc.line is not None:
        return {
            "error": {
                "code": "invalid_yaml",
                "message": str(exc),
                "line": exc.line,
                "column": exc.column,
            }
        }
    error: Json = {
        "code": "invalid_job_spec",
        "message": exc.problems[0].message,
        "problems": [
            {"message": problem.message, "field": problem.field} for problem in exc.problems
        ],
    }
    if exc.field is not None:
        error["field"] = exc.field
    return {"error": error}


@router.post(
    "/api/jobs/validate",
    response_model=JobValidateOk,
    responses={
        400: {
            "model": JobSpecErrorEnvelope,
            "description": "invalid_request (bad body), invalid_yaml (+ line/column), "
            "or invalid_job_spec (+ field)",
        }
    },
    openapi_extra=json_request(JobValidateRequest),
)
def validate_route(request: Request, body: bytes | None = Depends(raw_body)):
    data = _json_body(body)
    text = data.get("yaml")
    if not isinstance(text, str):
        raise ApiError(400, "invalid_request", "'yaml' must be a string")
    try:
        spec = parse_job_spec_text(text)
    except JobSpecError as exc:
        return to_response(400, _error_payload(exc))
    return to_response(
        200,
        {
            "valid": True,
            "version": spec.version,
            "project": spec.project,
            "jobs": [
                {"name": job.name, "schedule": job.schedule, "target": job.target, "apply": job.apply}
                for job in spec.jobs
            ],
        },
    )


@router.get("/api/jobs/templates", response_model=JobTemplatesPayload)
def templates_route(preset: str | None = None):
    if preset is None:
        return to_response(200, {"presets": dict(JOB_TEMPLATES)})
    if preset not in JOB_TEMPLATES:
        raise ApiError(404, "not_found", f"unknown preset: {preset!r}")
    return to_response(200, {"presets": {preset: JOB_TEMPLATES[preset]}})
