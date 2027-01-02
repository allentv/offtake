# Tasks

## 1. Grafana dashboards as code (spec: "Dashboards are shipped as versioned repo assets", "Shipped dashboards cover the full metric set")

Prerequisite: `add-control-plane-observability` has landed so the metric
registry and family names exist; read names from its registry, never from
assumptions (design D2).

- [x] 1.1 Create `deploy/grafana/dashboards/*.json` covering every metric
      family the metrics endpoint exposes, one dashboard per cohesive
      concern, unique UIDs — verify with a test that parses each file as
      valid Grafana dashboard JSON and asserts unique UIDs.
- [x] 1.2 Add the contract test (design D2): extract every metric
      identifier referenced by PromQL expressions in the shipped dashboards
      and assert each exists in the metrics registry, and that every
      registry family is queried by at least one panel — verify the test
      fails when a dashboard references a nonexistent family and when a
      family is renamed without updating the dashboards.
- [x] 1.3 Mark alert-worthy panels (thresholds/annotations) per the
      classification in `add-control-plane-observability`'s spec and leave
      informational panels unmarked — verify with a test that compares the
      marked panel set against the alert-worthy family set both ways.

## 2. Scrape and provisioning assets + Grafana docs (spec: "Scrape and datasource setup is documented", "Documented provisioning imports the dashboards")

- [x] 2.1 Add `deploy/grafana/` provisioning examples: Prometheus scrape
      job for `GET /api/metrics` (admin machine-identity bearer token per
      the sibling's D4, fixed job name, scrape interval) and Grafana
      provisioning (datasource + dashboard provider) wiring — verify the
      YAML parses and a schema check (`promtool check config` where
      available, else a YAML/schema test) accepts the scrape job.
- [x] 2.2 Add `docs/grafana.md` (nav-linked from
      `docs/www/.vitepress/config.ts`) documenting provisioning, the scrape
      job, the stability contract (renames are breaking), the alert-worthy
      panel mapping, and the alert-routing note that
      Alertmanager/Grafana-side routing for a signal replaces — never
      complements — built-in control-plane delivery (design D7), linking to
      the sibling's metric table instead of restating it — verify with
      `mise run docs-build` (dead-link gate) and by following the
      documented steps against a running stack.

## 3. Dependency amendment (design D3)

- [x] 3.1 Add `opentelemetry-sdk==1.46.2` and
      `opentelemetry-exporter-otlp-proto-http==1.46.2` to
      `pyproject.toml`, refresh `uv.lock`, and amend the closed list in
      `AGENTS.md:102-113` naming both packages and their new transitives
      (`protobuf`, `requests`) — verify with `uv sync` resolving cleanly and
      `uv run python -c "import opentelemetry.sdk, opentelemetry.exporter.otlp.proto.http.exporter"`.
- [x] 3.2 Measure the cost claimed in design D3: build `Dockerfile.app`
      before and after the pin and record the size delta in design D3 —
      verify the recorded delta matches the built image sizes.

## 4. Telemetry module (spec: opentelemetry-export requirements)

- [x] 4.1 Create `src/offtake/telemetry.py` (package root, mirrors
      `metrics.py` placement): with `OTEL_EXPORTER_OTLP_ENDPOINT` unset it
      is a no-op; when set it builds a `TracerProvider` with a bounded
      `BatchSpanProcessor` and the OTLP/HTTP exporter, default sampler
      `parentbased_always_on` overridable via standard `OTEL_*` variables —
      verify with tests using an injected in-process fake exporter (no
      sockets): endpoint unset ⇒ no provider/exporter created and requests
      unchanged; endpoint set ⇒ a request yields one span with route,
      method, and status attributes and the control-plane service name.
- [x] 4.2 Install the ASGI middleware seam: one span per inbound request,
      span name from the route template (never a raw path), response status
      recorded — verify with tests that two requests to the same route with
      different ids produce the same span name and that `GET /api/health`
      liveness behavior is unchanged.
- [x] 4.3 Propagate W3C trace context while enabled: extract incoming
      `traceparent` into the request span and inject `traceparent` at the
      outbound `urllib.request` seam used by the Airflow client
      (`src/offtake/orchestrators/airflow_api.py`) — verify with tests that
      an inbound header continues the trace id and an outbound call carries
      a `traceparent` for the same trace.
- [x] 4.4 Contain export failure: a failing/filled exporter must never
      delay or fail a request — verify with tests where the fake exporter
      raises and where the queue is full: responses are normal, no
      exception escapes, spans may drop.
- [x] 4.5 Call `telemetry` setup once from `create_app`
      (`src/offtake/webapi/app.py:129`) — verify with the existing webapi
      test subset (`uv run pytest tests -k "app or health or auth"`) that
      default behavior is identical to before and the OpenAPI document is
      unchanged.
- [x] 4.6 Add `docs/opentelemetry.md` (nav-linked from
      `docs/www/.vitepress/config.ts`) documenting enablement via
      `OTEL_EXPORTER_OTLP_ENDPOINT`, the default sampler/ratio/batching,
      collector-down behavior, and the OTLP → Tempo path in Grafana, plus
      `OTEL_*` rows in the `docs/install.md` env-var tables — verify with
      `mise run docs-build` and by enabling the variable against a local
      collector and observing exported spans.

## 5. Integration checks

- [x] 5.1 Run the targeted subset
      `uv run pytest tests -k "metrics or telemetry or grafana or dashboard"`
      (targeted, not the full gate).
- [x] 5.2 Run the full gate `mise run check` (ruff, pytest, pyrefly) and
      confirm zero errors, including the 500-line file budget for
      `telemetry.py` and the new assets/tests.

## Workflow follow-up

- On explicit user instruction: mark tasks complete, run
  `openspec validate add-grafana-opentelemetry-integration --strict` and
  `openspec validate --specs`, archive the change (after
  `add-control-plane-observability` has landed, per the stated dependency),
  and commit.
