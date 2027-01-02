"""Readiness and Prometheus exposition endpoints (add-control-plane-observability D1/D2/D5/D7).

``GET /api/health/ready`` evaluates three dependency probes — artifact
store, audit metadata DB, Airflow API — into a three-state verdict:
``ok`` (200), ``degraded`` (200, Airflow alone failed), ``unavailable``
(503, store or audit failed). Each evaluation is cached into the metric
registry as the ``offtake_dependency_check`` gauge so a ``/api/metrics``
scrape reports the last verdict without ever re-probing (D5: a scrape
must not block on a hanging Airflow, and must keep rendering while a
dependency is down).

``GET /api/metrics`` renders the registry in Prometheus text exposition
format, computing the cheap gauges (approvals backlog, develop
occupancy) on scrape. Both routes are undeclared at the permission map
→ fail-closed admin at the guard, with the scope registry mapping
``_READ_SCOPES`` for machine identities (D4, bearer scrape).

Response models live here, not in ``models.py`` (D7 — the same route
module pattern as ``develop_routes.py``): the 500-line budget keeps the
housekeeping models out of the shared file. The probes are module-level
functions so tests can monkeypatch them where they are called (repo
convention).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel

from .. import approvals, artifacts, audit, develop, metrics
from ..orchestrators import airflow_api
from .models import ERROR_RESPONSES
from .payloads import to_response

__all__ = ["router"]

log = logging.getLogger(__name__)

router = APIRouter(responses=ERROR_RESPONSES)


# --- dependency probes (module-level seams: tests monkeypatch these) -----------


def _probe_store() -> None:
    """Artifact store reachable: one S3 list, or one stat of the local root."""
    root = artifacts.artifacts_root()
    if artifacts.is_s3_uri(root):
        artifacts.list_objects(root)
    else:
        Path(root).stat()  # FileNotFoundError (an OSError) when missing


def _probe_audit() -> None:
    """Audit metadata DB readable: the head record resolves (None on a fresh store).

    OSError / ArtifactStoreError / CorruptDocument propagate — each names a
    real failure; ``None``/dict answers mean the store is reachable.
    """
    audit.read_head(audit.store_location())


def _probe_airflow() -> None:
    """Airflow API reachable: one round trip through the authenticated client.

    Reaching it IS the check (the 10 s timeout bounds the wait); the run
    list itself is discarded.
    """
    airflow_api.list_runs(limit=1)


def _evaluate() -> tuple[str, dict[str, dict[str, str]]]:
    """Run every probe, exception-tolerant: a check failure is a result, not an error.

    Returns ``(overall status, per-check results)``; only Airflow failing
    degrades (D2) — store or audit failure answers ``unavailable``.
    """
    probes = (
        ("artifact_store", _probe_store),
        ("audit_store", _probe_audit),
        ("airflow", _probe_airflow),
    )
    checks: dict[str, dict[str, str]] = {}
    hard_failure = False
    for key, probe in probes:
        try:
            probe()
        except Exception as exc:  # noqa: BLE001 — a probe can raise anything; the check converts it
            checks[key] = {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}
            if key != "airflow":
                hard_failure = True
        else:
            checks[key] = {"status": "ok"}
    if hard_failure:
        status = "unavailable"
    elif checks["airflow"]["status"] == "error":
        status = "degraded"
    else:
        status = "ok"
    return status, checks


# --- response models (D7: route-specific, co-located with the routes) ----------


class DependencyCheck(BaseModel):
    status: Literal["ok", "error"]
    detail: str | None = None


class ReadinessChecks(BaseModel):
    artifact_store: DependencyCheck
    audit_store: DependencyCheck
    airflow: DependencyCheck


class ReadinessStatus(BaseModel):
    status: Literal["ok", "degraded", "unavailable"]
    checks: ReadinessChecks


# --- routes --------------------------------------------------------------------


@router.get(
    "/api/health/ready",
    response_model=ReadinessStatus,
    responses={
        **ERROR_RESPONSES,
        503: {
            "model": ReadinessStatus,
            "description": "Artifact store or audit store unreachable (check detail names the failure)",
        },
    },
)
def readiness() -> Response:
    status, checks = _evaluate()
    # D5: cache the verdict for /api/metrics — 1 passed, 0 failed, per dependency.
    for key, result in checks.items():
        metrics.set_gauge(
            "offtake_dependency_check",
            0.0 if result["status"] == "error" else 1.0,
            dependency=key,
        )
    code = 503 if status == "unavailable" else 200
    return to_response(code, {"status": status, "checks": checks})


def _approval_gauges() -> None:
    """D5: pending-approval backlog computed on scrape — one directory read.

    A store that is down must not take the exposition with it (design
    risk bullet): the failure is logged and the render serves without
    these gauges.
    """
    try:
        records = approvals.list_records()
    except (artifacts.ArtifactStoreError, OSError) as exc:
        log.warning("approval gauges unavailable: %s", exc)
        return
    pending = [record for record in records if record.get("status") == "pending"]
    metrics.set_gauge("offtake_approvals_pending", len(pending))
    try:
        oldest = min(datetime.fromisoformat(record["requested_at"]) for record in pending)
        age = (datetime.now(UTC) - oldest).total_seconds()
    except (KeyError, TypeError, ValueError):
        # Empty queue or an unparsable timestamp: keep the count, skip the age.
        return
    metrics.set_gauge("offtake_approvals_oldest_pending_seconds", age)


@router.get(
    "/api/metrics",
    responses={
        **ERROR_RESPONSES,
        200: {
            "description": "Prometheus text exposition (version 0.0.4)",
            "content": {"text/plain": {"schema": {"type": "string"}}},
        },
    },
)
def scrape_metrics() -> Response:
    # Readiness results come only from the registry (D5): never probe here.
    _approval_gauges()
    metrics.set_gauge("offtake_develop_inflight", develop.inflight())
    return Response(content=metrics.render(), media_type="text/plain; version=0.0.4")
