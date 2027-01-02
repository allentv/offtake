"""FastAPI application factory, envelope exception handlers, and the public routes (adopt-fastapi-stack D1/D3).

One ordered guard (``guard.guard``) runs app-level for every matched route;
the 404/405 handlers invoke it directly so an unknown path classifies
through the guard first, exactly like stdlib ``route_request`` did before
dispatch. Every failure — framework or domain — answers with the uniform
``{"error": {"code", "message"}}`` envelope; FastAPI's ``{"detail": ...}``
default shape must never reach a client (invariant-tested).
"""

from __future__ import annotations

import logging
import os
import urllib.error
from collections.abc import Iterator
from functools import cache
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import artifacts, metrics, telemetry
from ..jobspec import JobSpecError
from . import (
    admin_routes,
    auth_routes,
    ci_routes,
    develop_routes,
    event_routes,
    jobs_routes,
    observability_routes,
    read_routes,
    run_routes,
)
from .docs_page import PAGE as DOCS_PAGE
from .guard import guard
from .models import ERROR_RESPONSES, HealthStatus, VersionInfo
from .payloads import ApiError, envelope, to_response

log = logging.getLogger(__name__)

__all__ = ["create_app", "get_app", "iter_routes"]


def _api_error_handler(_request: Request, exc: ApiError) -> Response:
    return envelope(exc.status, exc.code, str(exc))


async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    """404/405 route failures classify through the guard FIRST (D2), then answer.

    This mirrors the stdlib order: guard (401/403) -> dispatch (404) or
    method gate (405), with the same messages ``_route`` produced.
    """
    try:
        await guard(request)
    except ApiError as api_exc:
        return _api_error_handler(request, api_exc)
    path = request.url.path
    method = request.method
    if exc.status_code == 405:
        return envelope(405, "method_not_allowed", f"{method} not allowed for {path}")
    if exc.status_code == 404:
        return envelope(404, "not_found", f"no route for {method} {path}")
    return envelope(exc.status_code, "bad_request", str(exc.detail))


async def _validation_handler(_request: Request, exc: RequestValidationError) -> Response:
    """Pydantic validation failures answer in the envelope, never ``detail``.

    A JSON parse failure keeps the stdlib ``_json_body`` wording so body
    contracts stay byte-identical for clients.
    """
    errors = exc.errors()
    first: dict[str, Any] = errors[0] if errors else {}
    if first.get("type") == "json_invalid":
        return envelope(400, "invalid_request", "request body must be JSON")
    return envelope(400, "invalid_request", f"invalid request: {first.get('msg', 'validation failed')}")


# The stdlib route_request classified every handler exception into an
# envelope (adopt-fastapi-stack D3 keeps the mapping byte-identical).
# Starlette resolves handlers along the MRO, so urllib's HTTPError ->
# URLError -> OSError chain picks its most specific handler first.


def _job_spec_error(_request: Request, exc: JobSpecError) -> Response:
    log.warning("job spec unavailable: %s", exc)
    return envelope(500, "internal_error", f"job spec unavailable: {exc}")


def _store_error(_request: Request, exc: artifacts.ArtifactStoreError) -> Response:
    metrics.inc("offtake_store_unavailable_total")
    log.warning("artifact store unavailable: %s", exc)
    return envelope(503, "store_unavailable", str(exc))


def _upstream_http(_request: Request, exc: urllib.error.HTTPError) -> Response:
    log.warning("airflow API error: %s", exc)
    return envelope(502, "upstream_error", f"airflow API returned HTTP {exc.code}")


def _upstream_url(_request: Request, exc: urllib.error.URLError) -> Response:
    log.warning("airflow API unreachable: %s", exc)
    return envelope(502, "upstream_error", f"airflow API unreachable: {exc}")


def _os_error(_request: Request, exc: OSError) -> Response:
    log.warning("internal error: %s", exc)
    return envelope(500, "internal_error", f"internal error: {exc}")


def _malformed(_request: Request, exc: ValueError | KeyError) -> Response:
    log.warning("malformed upstream response: %s", exc)
    return envelope(502, "upstream_error", f"malformed airflow response: {exc}")


def _on(app: FastAPI, exc_type: type[Exception], handler: Any) -> None:
    """Register a precisely-typed handler against the registry's wider contract.

    Handlers declare their concrete exception for precision inside the
    body; the registry takes ``(Request, Exception) -> response``. One
    widened parameter here instead of a cast at every registration.
    """
    app.add_exception_handler(exc_type, handler)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Offtake control plane",
        # Our own docs routes (/api/docs, /api/openapi.json) own the surface
        # per the api-docs spec; FastAPI's defaults (/docs, /openapi.json)
        # would bypass it — and the route walkers would see stray paths.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        # No redirects ever: the stdlib router answered the raw path directly
        # (the normalization middleware below keeps trailing slashes matching).
        redirect_slashes=False,
        # The whole guard as ONE ordered dependency (D2): bearer -> device ->
        # session -> permission, evaluated for every matched route.
        dependencies=[Depends(guard)],
    )

    @app.middleware("http")
    async def _normalize_path(request: Request, call_next):
        # _route split on "/" and dropped empty segments, so "/api/jobs/"
        # matched "/api/jobs". One normalization keeps that matching for
        # both the in-process facade and the real server path.
        segments = [segment for segment in request.scope.get("path", "/").split("/") if segment]
        request.scope["path"] = "/" + "/".join(segments)
        response = await call_next(request)
        # Counted after routing so the label is the matched route TEMPLATE
        # (metrics.route_label reads scope["route"], never the raw path).
        metrics.inc(
            "offtake_http_requests_total",
            method=request.method,
            status=str(response.status_code),
            route=metrics.route_label(request.scope),
        )
        return response

    _on(app, ApiError, _api_error_handler)
    _on(app, StarletteHTTPException, _http_exception_handler)
    _on(app, RequestValidationError, _validation_handler)
    _on(app, JobSpecError, _job_spec_error)
    _on(app, artifacts.ArtifactStoreError, _store_error)
    _on(app, urllib.error.HTTPError, _upstream_http)
    _on(app, urllib.error.URLError, _upstream_url)
    _on(app, OSError, _os_error)
    _on(app, ValueError, _malformed)
    _on(app, KeyError, _malformed)

    app.include_router(auth_routes.router)
    app.include_router(read_routes.router)
    app.include_router(jobs_routes.router)
    app.include_router(run_routes.router)
    app.include_router(ci_routes.router)
    app.include_router(event_routes.router)
    app.include_router(admin_routes.router)
    app.include_router(develop_routes.router)
    app.include_router(observability_routes.router)

    @app.get("/api/health", response_model=HealthStatus, responses=ERROR_RESPONSES)
    def health() -> Response:
        return to_response(200, {"status": "ok"})

    @app.get("/api/version", response_model=VersionInfo, responses=ERROR_RESPONSES)
    def version() -> Response:
        # Version pin (add-dev-proxy D7 contract): public like health so a
        # pre-grant `offtake doctor` can compare local dbt against the stack.
        return to_response(200, {"dbt_version": os.environ.get("OFFTAKE_DBT_VERSION")})

    @app.get("/api/openapi.json", response_model=dict[str, Any], responses=ERROR_RESPONSES)
    def openapi_route() -> Response:
        # api-docs spec: the generated contract, built from the very routes
        # and models serving traffic — public like health (spec scenario 4).
        return to_response(200, app.openapi())

    @app.get(
        "/api/docs",
        responses={
            **ERROR_RESPONSES,
            200: {
                "description": "Interactive API documentation",
                "content": {"text/html": {"schema": {"type": "string"}}},
            },
        },
    )
    def docs_route() -> Response:
        # api-docs spec: interactive page, served locally (no CDN) under
        # /api/ because the proxy reserves /docs/ for the dbt docs site.
        return Response(content=DOCS_PAGE, media_type="text/html; charset=utf-8")

    # add-grafana-opentelemetry-integration task 4.5: telemetry setup runs
    # once per app creation — added after the other middleware, so the span
    # sees the final response status. Disabled (no OTEL_EXPORTER_OTLP_ENDPOINT)
    # it adds nothing at all.
    telemetry.setup(app)

    return app


def iter_routes(container: Any) -> Iterator[Any]:
    """Flatten a route table, recursing into included routers.

    ``include_router`` nests the family routers behind ``_IncludedRouter``
    wrappers; the drift walkers and the parity test need the leaf API
    routes with their full paths.
    """
    for route in getattr(container, "routes", []):
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from iter_routes(inner)
        elif getattr(route, "path", None) is not None:
            yield route


@cache
def get_app() -> FastAPI:
    """The process-wide app: stateless (all seams ride the scope state)."""
    return create_app()
