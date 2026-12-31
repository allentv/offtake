"""Read-family routes: jobs, store reads, environments (adopt-fastapi-stack D1).

Thin declarative wrappers — the handlers in :mod:`offtake.webapi.reads`
keep their signatures and module globals (the ``monkeypatch`` test seams),
the wrappers supply the seams the stdlib ``_route`` used to pass.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from ..jobspec import load_job_spec
from .models import (
    ERROR_RESPONSES,
    CatalogDocument,
    EnvironmentsPayload,
    FreshnessSnapshot,
    JobsList,
    LineageGraph,
)
from .payloads import default_jobs_file, job_payload, to_response
from .reads import _catalog, _environments, _freshness, _lineage_graph
from .seams import seam, store_root_of

router = APIRouter(responses=ERROR_RESPONSES)


@router.get("/api/jobs", response_model=JobsList)
def jobs_route(request: Request):
    spec = load_job_spec(seam(request, "jobs_file") or default_jobs_file())
    return to_response(200, {"jobs": [job_payload(job) for job in spec.jobs]})


@router.get("/api/freshness", response_model=FreshnessSnapshot)
def freshness_route(request: Request):
    return to_response(*_freshness(store_root_of(request)))


@router.get("/api/lineage", response_model=LineageGraph)
def lineage_route(request: Request):
    return to_response(*_lineage_graph(store_root_of(request)))


@router.get("/api/catalog", response_model=CatalogDocument)
def catalog_route(request: Request):
    return to_response(*_catalog(store_root_of(request)))


@router.get("/api/environments", response_model=EnvironmentsPayload)
def environments_route():
    # Environment settings (add-environment-settings, design D1/D2/D3).
    return to_response(*_environments())
