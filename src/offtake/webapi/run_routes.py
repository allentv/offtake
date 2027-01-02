"""Run-family routes: history, detail, triggers, approval overlay (adopt-fastapi-stack D1).

Thin declarative wrappers — the handlers in :mod:`offtake.webapi.runs`
and :mod:`offtake.webapi.reads` keep their signatures and module globals
(the ``monkeypatch`` test seams), the wrappers supply the seams the
stdlib ``_route`` used to pass positionally.
"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote

from fastapi import APIRouter, Depends, Request

from .models import (
    ERROR_RESPONSES,
    ApplyDecision,
    ApplyDecisionRequest,
    ApplyRequestList,
    ArtifactDocument,
    BlastRadius,
    RunDetail,
    RunResults,
    RunsList,
    StepLogPayload,
    TriggerResult,
    json_request,
)
from .payloads import to_response
from .reads import _blast_radius, _run_artifact, _run_results
from .runs import (
    _apply_decision,
    _apply_requests,
    _rerun,
    _run_detail,
    _run_logs,
    _runs_list,
    _trigger_job,
)
from .seams import principal, raw_body, seam, store_root_of

router = APIRouter(responses=ERROR_RESPONSES)


@router.get("/api/runs", response_model=RunsList)
def runs_list_route(request: Request):
    return to_response(
        *_runs_list(parse_qs(request.url.query), seam(request, "jobs_file"), store_root_of(request))
    )


@router.get("/api/runs/{run_id}", response_model=RunDetail)
def run_detail_route(request: Request, run_id: str):
    return to_response(*_run_detail(unquote(run_id), store_root_of(request)))


@router.get("/api/runs/{run_id}/results", response_model=RunResults)
def run_results_route(request: Request, run_id: str):
    return to_response(*_run_results(unquote(run_id), store_root_of(request)))


@router.get("/api/runs/{run_id}/logs/{step}", response_model=StepLogPayload)
def run_logs_route(request: Request, run_id: str, step: str):
    # keep_blank_values: an explicit-but-empty ``?offset=`` must 400, not
    # silently read as the default (add-run-log-pane contract).
    query = parse_qs(request.url.query, keep_blank_values=True)
    return to_response(*_run_logs(unquote(run_id), unquote(step), query))


@router.get("/api/runs/{run_id}/blast-radius", response_model=BlastRadius)
def run_blast_radius_route(request: Request, run_id: str):
    return to_response(*_blast_radius(unquote(run_id), store_root_of(request)))


@router.get("/api/runs/{run_id}/artifacts/{name}", response_model=ArtifactDocument)
def run_artifact_route(request: Request, run_id: str, name: str):
    return to_response(*_run_artifact(unquote(run_id), unquote(name), store_root_of(request)))


@router.post("/api/jobs/{name}/run", response_model=TriggerResult)
def trigger_job_route(request: Request, name: str):
    return to_response(
        *_trigger_job(unquote(name), seam(request, "jobs_file"), principal(request), store_root_of(request))
    )


@router.post("/api/runs/{run_id}/rerun", response_model=TriggerResult)
def rerun_route(request: Request, run_id: str):
    return to_response(
        *_rerun(unquote(run_id), seam(request, "jobs_file"), principal(request), store_root_of(request))
    )


@router.get("/api/apply-requests", response_model=ApplyRequestList)
def apply_requests_route(request: Request):
    return to_response(*_apply_requests(parse_qs(request.url.query), store_root_of(request)))


@router.post(
    "/api/apply-requests/{run_id}/approve",
    response_model=ApplyDecision,
    openapi_extra=json_request(ApplyDecisionRequest, required=False),
)
def apply_approve_route(request: Request, run_id: str, body: bytes | None = Depends(raw_body)):
    return to_response(
        *_apply_decision(unquote(run_id), "approved", body, store_root_of(request), principal(request))
    )


@router.post(
    "/api/apply-requests/{run_id}/reject",
    response_model=ApplyDecision,
    openapi_extra=json_request(ApplyDecisionRequest, required=False),
)
def apply_reject_route(request: Request, run_id: str, body: bytes | None = Depends(raw_body)):
    return to_response(
        *_apply_decision(unquote(run_id), "rejected", body, store_root_of(request), principal(request))
    )
