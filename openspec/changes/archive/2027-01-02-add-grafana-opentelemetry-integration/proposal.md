# Proposal

## Why

The sibling change `add-control-plane-observability` gives the control plane
a Prometheus metrics endpoint (`GET /api/metrics`, bounded text exposition,
alert-worthy classification) — but nothing outside the process consumes it
yet: zero hits for `prometheus|grafana|opentelemetry|tracing|scrape` across
`docs/*.md`, `openspec/specs/`, `.woodpecker.yml`, and `docker-compose.yml`
(verified this session; the only grep hit is the word "purporting" in
`openspec/specs/develop/spec.md:178`). An operator running Grafana today has
no dashboards to import, no scrape job to paste, no contract telling them
which metric names are safe to build alerts on, and no way to get traces out
of the control plane at all. This change makes the control plane a
first-class citizen of an operator's existing observability stack.

## What Changes

- **Grafana: shipped dashboards + a metric stability contract.** Dashboards
  as code in a new `deploy/grafana/` directory (the repo's existing
  deploy-asset convention: `deploy/fixtures/`, `config/caddy/`), a documented
  Prometheus scrape job for `GET /api/metrics` (admin bearer-token auth per
  the sibling's D4), and a compatibility contract: the metric family names
  and label keys the shipped dashboards query are pinned — renaming or
  re-labeling them is a breaking change that must update the dashboards in
  the same change. Panels for the five alert-worthy families map to the
  sibling's classification; informational panels stay unmarked.
- **OpenTelemetry: OTLP trace export from the control plane.** Opt-in via
  standard `OTEL_*` environment variables; when no endpoint is configured
  nothing is instrumented and no export path exists.
- **Dependency amendment (flagged).** `opentelemetry-sdk` and
  `opentelemetry-exporter-otlp-proto-http` (plus their pinned transitive
  dependencies) are added to the closed runtime-dependency list in
  `AGENTS.md:102-113`. Nothing in the stdlib can encode OTLP or speak
  protobuf; the full amendment (packages, costs, sampler policy,
  collector-down behavior) is written out in `design.md` D2–D4 as AGENTS.md
  requires. The no-dependency subset (W3C `traceparent` propagation only,
  no export) is considered and deferred — rationale in design D5.
- **No new metrics of our own.** This change consumes the sibling's metric
  set as-is; it does not add, rename, or re-label any metric. Any need for a
  new family is stated as a requirement against that contract (see
  design.md Risks), not silently patched here.
- **Docs.** Two new pages — `docs/grafana.md` and `docs/opentelemetry.md` —
  nav-linked from `docs/www/.vitepress/config.ts` (same nav slots as
  `alerting`, config.ts:119,150); they link to the sibling's
  `docs/observability.md` instead of restating the metric table (one idea
  per document, AGENTS.md conventions).

## Capabilities

### New Capabilities

- `grafana-integration`: the repo-side compatibility surface between the
  control plane's metrics endpoint and Grafana — the stability contract on
  metric names/labels consumed by shipped dashboards, dashboards shipped as
  code with a documented provisioning/scrape path, and panel mapping to the
  alert-worthy classification. Grafana itself stays external; this
  capability owns what this repo promises and ships.

- `opentelemetry-export`: OTLP trace export from the control-plane HTTP
  service — opt-in configuration via standard `OTEL_*` variables, W3C
  trace-context propagation, and the guarantee that telemetry export failure
  (collector down, queue full) never affects request handling.

### Modified Capabilities

(none — additions only. `api-docs` is unaffected: no new endpoints are
introduced. `run-alerting` and the sibling `add-control-plane-alert-delivery`
are referenced, not changed: this change delivers no alerts.)

## Impact

- **Code**: new dashboard/provisioning assets under `deploy/grafana/`; a
  small telemetry module wiring the OpenTelemetry SDK at app creation
  (`src/offtake/webapi/app.py` `create_app`, entry via
  `src/offtake/webapi/server.py:34`); no changes to route contracts or the
  metrics registry owned by `add-control-plane-observability`.
- **Dependencies**: +`opentelemetry-sdk`, +`opentelemetry-exporter-otlp-proto-http`
  and their pinned transitives (flagged amendment to AGENTS.md:102-113,
  detailed in design.md); no other additions. The sibling's zero-dependency
  hand-rolled exposition (its design D3) is untouched — no
  `prometheus-client`.
- **API/ops**: no new endpoints; new environment variables
  (`OTEL_EXPORTER_OTLP_ENDPOINT` and friends) documented in
  `docs/install.md` env-var tables; container image grows by the OTel wheels
  (cost quantified in design D3).
- **Related changes (not bundled)**: `add-control-plane-observability`
  (dependency — supplies everything this change consumes),
  `add-control-plane-alert-delivery` (delivery of control-plane alerts to
  channels — referenced, not duplicated), `run-alerting` (dbt-run
  notifications — untouched).
