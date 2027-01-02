"""Tests for the OTLP telemetry path (add-grafana-opentelemetry-integration, tasks 4.1-4.6).

Maps spec scenarios to tests:

    Endpoint unset — no export path      -> test_endpoint_unset_adds_no_export_path
    Endpoint set — spans exported        -> test_request_produces_one_bounded_span
    Request span created                 -> test_request_produces_one_bounded_span
    Inbound trace continued              -> test_inbound_traceparent_continued
    Outbound calls carry context         -> test_outbound_call_carries_the_same_trace
    Collector down                       -> test_exporter_failure_never_fails_a_request
    Queue full                           -> test_full_queue_drops_without_blocking
    Sampler reconfigured without code change -> test_sampler_follows_standard_env
    Acceptance (task 4.6): a real collector receives OTLP over HTTP
                                             -> test_real_otlp_export_reaches_local_collector
    Liveness unchanged (task 4.2)        -> test_health_liveness_unchanged
    Setup seam (task 4.5)                -> test_create_app_calls_setup_once
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from opentelemetry.sdk.trace import sampling
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from starlette.testclient import TestClient

from offtake import telemetry
from offtake.webapi.app import create_app


class _FakeExporter(SpanExporter):
    """In-process sink: records spans, opens no sockets (design D4 test seam)."""

    def __init__(self) -> None:
        self.spans: list = []
        self.raise_on_export = False
        self.block_event: threading.Event | None = None  # simulates a hung collector
        self.export_started: threading.Event | None = None

    def export(self, spans):
        if self.export_started is not None:
            self.export_started.set()
        if self.block_event is not None:
            self.block_event.wait(timeout=5)  # bounded so a failed test cannot hang the suite
        if self.raise_on_export:
            raise RuntimeError("collector down")
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS


class _FakeAirflowResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return b'{"dag_runs": []}'


def _no_guard() -> None:
    """Guard seam: let the handler run so a full inbound-outbound trace happens."""


def _build_app(monkeypatch, *, export: bool = True, guard=None):
    """`create_app` with telemetry wired to a fake exporter — no sockets ever."""
    exporter = _FakeExporter()
    if export:
        monkeypatch.setenv(telemetry.ENDPOINT_ENV, "http://127.0.0.1:9")
        monkeypatch.setattr(telemetry, "_span_exporter", lambda: exporter)
    else:
        monkeypatch.delenv(telemetry.ENDPOINT_ENV, raising=False)
        monkeypatch.setattr(
            telemetry, "_span_exporter", lambda: (_ for _ in ()).throw(AssertionError("exporter built while off"))
        )
    captured: dict = {}
    original = telemetry.setup

    def _spy(app, **kwargs):
        provider = original(app, **kwargs)
        captured["provider"] = provider
        return provider

    monkeypatch.setattr(telemetry, "setup", _spy)
    if guard is not None:
        monkeypatch.setattr("offtake.webapi.app.guard", guard)
    return create_app(), exporter, captured.get("provider")


@pytest.fixture
def traced(monkeypatch):
    app, exporter, provider = _build_app(monkeypatch)
    assert provider is not None, "endpoint set must yield a provider"
    active = provider  # narrowed for the teardown below
    with TestClient(app) as client:
        yield client, exporter, active
    active.shutdown()


def _traceparent(trace_id: str) -> dict[str, str]:
    return {"traceparent": f"00-{trace_id}-00f067aa0ba902b7-01"}


# --- 4.1: opt-in configuration ----------------------------------------------


def test_endpoint_unset_adds_no_export_path(monkeypatch):
    app, _, provider = _build_app(monkeypatch, export=False)

    assert provider is None
    assert not any(entry.cls is telemetry._RequestTracer for entry in app.user_middleware)
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_sampler_follows_standard_env(monkeypatch):
    monkeypatch.setenv(telemetry.ENDPOINT_ENV, "http://127.0.0.1:9")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "traceidratio")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0.5")

    app, _, provider = _build_app(monkeypatch)
    assert provider is not None
    assert isinstance(provider.sampler, sampling.TraceIdRatioBased), "standard sampler env must win"
    provider.shutdown()

    monkeypatch.delenv("OTEL_TRACES_SAMPLER")
    monkeypatch.delenv("OTEL_TRACES_SAMPLER_ARG")
    app, _, provider = _build_app(monkeypatch)
    assert provider is not None
    assert isinstance(provider.sampler, sampling.ParentBased), "default is parentbased_always_on"
    provider.shutdown()


# --- 4.2: request spans ------------------------------------------------------


def test_request_produces_one_bounded_span(traced):
    client, exporter, provider = traced
    response = client.get("/api/health")
    provider.force_flush()

    assert response.status_code == 200
    assert len(exporter.spans) == 1
    span = exporter.spans[0]
    assert span.name == "/api/health"
    assert span.attributes["http.request.method"] == "GET"
    assert span.attributes["http.route"] == "/api/health"
    assert span.attributes["http.response.status_code"] == 200
    assert span.resource.attributes["service.name"] == telemetry.SERVICE_NAME


def test_span_name_is_the_route_template(traced):
    client, exporter, provider = traced
    first = client.get("/api/ci/runs/run-111")
    second = client.get("/api/ci/runs/run-222")
    provider.force_flush()

    assert {first.status_code, second.status_code} <= {200, 401, 404}
    names = [span.name for span in exporter.spans]
    assert names == ["/api/ci/runs/{run_id}", "/api/ci/runs/{run_id}"]
    assert not any("run-111" in name or "run-222" in name for name in names), "raw paths never become names"


def test_health_liveness_unchanged(traced):
    client, _, provider = traced
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    provider.force_flush()  # tracing on must not alter the liveness contract


# --- 4.3: W3C trace context --------------------------------------------------


def test_inbound_traceparent_continued(traced):
    client, exporter, provider = traced
    trace_id = "0123456789abcdef0123456789abcdef"
    client.get("/api/health", headers=_traceparent(trace_id))
    provider.force_flush()

    assert len(exporter.spans) == 1
    assert exporter.spans[0].context.trace_id == int(trace_id, 16)


def test_outbound_call_carries_the_same_trace(monkeypatch):
    app, exporter, provider = _build_app(monkeypatch, guard=_no_guard)
    assert provider is not None
    captured: dict[str, str] = {}

    def _fake_urlopen(request, timeout=None):
        captured.update({key.lower(): value for key, value in request.header_items()})
        return _FakeAirflowResponse()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    with TestClient(app) as client:
        # /api/health/ready probes Airflow -> one outbound urllib call.
        response = client.get("/api/health/ready", headers=_traceparent(trace_id))
        provider.force_flush()

    assert response.status_code in (200, 503)  # verdict depends on local store state
    assert "traceparent" in captured, "outbound request had no trace context"
    assert captured["traceparent"].split("-")[1] == trace_id, "outbound call left the trace"
    assert exporter.spans, "the inbound request produced no span"
    assert exporter.spans[0].context.trace_id == int(trace_id, 16)


# --- 4.4: export failure containment ----------------------------------------


def test_exporter_failure_never_fails_a_request(monkeypatch):
    app, exporter, provider = _build_app(monkeypatch)
    assert provider is not None
    exporter.raise_on_export = True

    with TestClient(app) as client:
        for _ in range(3):
            assert client.get("/api/health").status_code == 200
        provider.force_flush()  # the SDK's batch thread logs the failure, nothing raises

    assert exporter.spans == []  # dropped spans are the allowed cost


def test_full_queue_drops_without_blocking(monkeypatch):
    monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", "2")
    monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "2")  # must not exceed the queue (SDK validation)
    monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "10")
    app, exporter, provider = _build_app(monkeypatch)
    assert provider is not None
    # A hung export pins the only worker: the bounded queue can no longer drain,
    # which is exactly the scenario the spec pins.
    exporter.block_event = threading.Event()
    exporter.export_started = threading.Event()

    try:
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
            assert exporter.export_started.wait(timeout=5), "batch thread never engaged"
            statuses = [client.get("/api/health").status_code for _ in range(9)]
        assert statuses == [200] * 9, "a saturated queue must not affect responses"
        assert exporter.spans == [], "the hung export holds the spans; nothing else exported"
    finally:
        exporter.block_event.set()
    provider.shutdown()  # releases and drains what the bounded queue held
    assert 0 < len(exporter.spans) < 10, "the overflow was dropped, not buffered or blocked on"


# --- 4.5: the create_app seam ------------------------------------------------


def test_create_app_calls_setup_once(monkeypatch):
    calls: list = []
    original = telemetry.setup

    def _spy(app, **kwargs):
        calls.append(app)
        return original(app, **kwargs)

    monkeypatch.setattr(telemetry, "setup", _spy)
    monkeypatch.delenv(telemetry.ENDPOINT_ENV, raising=False)
    create_app()

    assert len(calls) == 1, "telemetry setup must run exactly once per app creation"


# --- 4.6: acceptance against a local collector (no docker, no external net) --


def test_real_otlp_export_reaches_local_collector(monkeypatch):
    received: list[tuple[str, bytes, str]] = []

    class _Collector(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server naming
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append((self.path, body, self.headers.get("Content-Type", "")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # keep test output clean
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Collector)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    provider = None
    try:
        # Real enablement path: only the endpoint env, real SDK, real OTLP/HTTP exporter.
        monkeypatch.setenv(telemetry.ENDPOINT_ENV, f"http://127.0.0.1:{server.server_address[1]}")
        captured: dict = {}
        original = telemetry.setup

        def _spy(app, **kwargs):
            captured["provider"] = original(app, **kwargs)
            return captured["provider"]

        monkeypatch.setattr(telemetry, "setup", _spy)
        app = create_app()
        provider = captured["provider"]
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
            provider.force_flush()

        assert received, "the collector received no export"
        path, body, content_type = received[0]
        assert path == "/v1/traces"
        assert "protobuf" in content_type
        assert body, "OTLP protobuf payload must not be empty"
    finally:
        if provider is not None:
            provider.shutdown()
        server.shutdown()
