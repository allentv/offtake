"""CI + D7 artifact-transport routes (adopt-fastapi-stack D1).

``add-ci-runner-topology`` D2/D3: create stages a run for the worker;
status and topology are plain file reads of what it writes back. D6: the
artifact API is the transport over the D7 layout. Thin wrappers over the
handlers in :mod:`offtake.webapi.ci`.
"""

from __future__ import annotations

from urllib.parse import unquote

from fastapi import APIRouter, Depends, Request

from .ci import _artifact_get, _artifact_post, _ci_create, _ci_status, _ci_topology
from .models import (
    ERROR_RESPONSES,
    ArtifactDocument,
    ArtifactPostRequest,
    ArtifactWritten,
    CiCreated,
    CiCreateRequest,
    CiRunRecord,
    CiTopology,
    json_request,
)
from .payloads import to_response
from .seams import raw_body, store_root_of

router = APIRouter(responses=ERROR_RESPONSES)


@router.post(
    "/api/ci/runs",
    response_model=CiCreated,
    status_code=201,
    openapi_extra=json_request(CiCreateRequest),
)
def ci_create_route(request: Request, body: bytes | None = Depends(raw_body)):
    return to_response(*_ci_create(body, store_root_of(request)))


@router.get("/api/ci/runs/{run_id}", response_model=CiRunRecord)
def ci_status_route(run_id: str, request: Request):
    return to_response(*_ci_status(unquote(run_id), store_root_of(request)))


@router.get("/api/ci/topology", response_model=CiTopology)
def ci_topology_route(request: Request):
    return to_response(*_ci_topology(store_root_of(request)))


@router.get("/api/artifacts/{project}/{environment}/{name}", response_model=ArtifactDocument)
def artifact_get_route(project: str, environment: str, name: str, request: Request):
    return to_response(
        *_artifact_get(unquote(project), unquote(environment), unquote(name), store_root_of(request))
    )


@router.post(
    "/api/artifacts/{project}/{environment}/{name}",
    response_model=ArtifactWritten,
    openapi_extra=json_request(ArtifactPostRequest),
)
def artifact_post_route(
    project: str, environment: str, name: str, request: Request, body: bytes | None = Depends(raw_body)
):
    return to_response(
        *_artifact_post(unquote(project), unquote(environment), unquote(name), body, store_root_of(request))
    )
