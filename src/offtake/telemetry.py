"""Opt-in OTLP trace export for the control-plane HTTP service (add-grafana-opentelemetry-integration D4).

Enabled purely by configuration: with ``OTEL_EXPORTER_OTLP_ENDPOINT``
unset, :func:`setup` returns without creating a provider, an exporter, a
thread, or a middleware — the app is exactly what it was. When set, one
span is created per inbound request (name = route template, never a raw
path), exported over OTLP/HTTP to the configured collector with the
control-plane service name, and W3C ``traceparent`` is honored inbound
(:mod:`opentelemetry.propagate`) and injected outbound (:func:`inject`).

Sampler selection and export batching follow the standard ``OTEL_*``
variables: the SDK resolves ``OTEL_TRACES_SAMPLER``/``OTEL_TRACES_SAMPLER_ARG``
(default ``parentbased_always_on``) and ``OTEL_BSP_*`` queue/interval bounds
when those arguments are left unset, which is what this module does —
documented in ``docs/opentelemetry.md``.

Export is contained by construction (spec: "Telemetry failure never affects
request handling"): the exporter only ever runs on the SDK's background
batch thread behind a bounded, drop-on-full queue, so a dead collector
costs dropped spans and log lines — never a response. Nothing here is
imported on the request path beyond the always-installed OpenTelemetry API
layer; the SDK and exporter are imported lazily inside :func:`setup`.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.trace import SpanKind, Status, StatusCode, use_span

from .metrics import UNMATCHED

log = logging.getLogger(__name__)

__all__ = ["ENDPOINT_ENV", "SERVICE_NAME", "enabled", "inject", "setup"]

#: The one switch for the feature (standard OpenTelemetry variable).
ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"
#: Fixed service identity on every exported span; Resource.create pins it
#: explicitly, so it is not env-overridable (documented in docs/opentelemetry.md).
SERVICE_NAME = "offtake-control-plane"
_TRACER_NAME = "offtake.control_plane"

_PROPAGATOR = TraceContextTextMapPropagator()


def enabled() -> bool:
    """Is trace export configured? Empty/unset means off."""
    return bool((os.environ.get(ENDPOINT_ENV) or "").strip())


def inject(carrier: dict[str, str]) -> None:
    """Write ``traceparent`` for the active span into ``carrier`` (task 4.3).

    No-op while no span is active (telemetry off), so the outbound seam in
    ``orchestrators.airflow_api`` can call it unconditionally.
    """
    _PROPAGATOR.inject(carrier)


def _route_name(scope: Any) -> str:
    """The matched route template, else the bounded unmatched fallback.

    Mirrors ``metrics.route_label``: a raw path (with run ids or usernames)
    never becomes a span name either.
    """
    path = getattr(scope.get("route"), "path", "")
    return path if isinstance(path, str) and path else UNMATCHED


def _span_exporter() -> Any:
    """The OTLP/HTTP exporter — endpoint, protocol, headers from OTEL_* env."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter()


class _RequestTracer:
    """ASGI middleware: one span per inbound request (tasks 4.2-4.4).

    Created with a placeholder name and renamed to the route template after
    routing (the template exists only then); status and attributes are
    recorded from the response that actually went out. Export itself never
    happens here — spans land on the bounded batch queue.
    """

    def __init__(self, app: Any, *, tracer: Any) -> None:
        self._app = app
        self._tracer = tracer

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        headers = {key.decode("latin-1"): value.decode("latin-1") for key, value in scope.get("headers", [])}
        parent = _PROPAGATOR.extract(headers)
        status = {"code": 500}

        async def _capture(message: Any) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        span = self._tracer.start_span("http.request", context=parent, kind=SpanKind.SERVER)
        with use_span(span, end_on_exit=True):
            try:
                await self._app(scope, receive, _capture)
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                self._mark(span, scope, status_code=None)
                raise
            span.update_name(_route_name(scope))
            self._mark(span, scope, status_code=status["code"])
            span.set_status(Status(StatusCode.ERROR if status["code"] >= 500 else StatusCode.OK))

    @staticmethod
    def _mark(span: Any, scope: Any, *, status_code: int | None) -> None:
        """The three attributes the spec pins — no payload data, bounded names."""
        span.set_attribute("http.request.method", scope.get("method", ""))
        span.set_attribute("http.route", _route_name(scope))
        if status_code is not None:
            span.set_attribute("http.response.status_code", status_code)


def setup(app: Any, *, exporter: Any = None) -> Any:
    """Install request tracing on ``app``; return the TracerProvider or None.

    The one seam ``create_app`` calls (D4): disabled means nothing is added.
    ``exporter`` is the test seam — an injected exporter bypasses the
    collector entirely so no test opens a socket (design D4).
    """
    if exporter is None and not enabled():
        return None
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    # Sampler left to the SDK: OTEL_TRACES_SAMPLER(_ARG) or parentbased_always_on.
    # Batch bounds left to OTEL_BSP_* (bounded, drop-on-full queue).
    provider.add_span_processor(BatchSpanProcessor(exporter or _span_exporter()))
    app.add_middleware(_RequestTracer, tracer=provider.get_tracer(_TRACER_NAME))
    log.info("trace export enabled: endpoint=%s service=%s", os.environ.get(ENDPOINT_ENV), SERVICE_NAME)
    return provider
