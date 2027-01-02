# Design

## Context

- **Dependency on `add-control-plane-observability` (must land first).**
  This change consumes, and never changes, what that sibling specifies:
  `GET /api/metrics` Prometheus text exposition with a fixed metric family
  set, admin-fail-closed auth (its D4: scrape with a machine-identity
  bearer token), and the alert-worthy classification (its spec: failed
  dependency readiness checks, `store_unavailable`, approval age, audit
  write failures, develop timeouts — the other families informational).
  Its metrics module (`src/offtake/metrics.py`) and route module
  (`src/offtake/webapi/observability_routes.py`) are named in its design
  D3/D7; nothing in this change touches them. If a dashboard ever needs a
  metric that doesn't exist, that is a requirement stated against that
  change's contract, not an addition smuggled in here (proposal.md).
  That sibling chose hand-rolled stdlib exposition specifically to avoid a
  dependency amendment (its D3, naming `prometheus-client` as the
  alternative) — this change keeps that promise: no Prometheus library.
- **Nothing consumes observability data externally today.** Verified this
  session: zero real hits for `prometheus|grafana|opentelemetry|tracing|
  scrape` in `docs/*.md`, `openspec/specs/`, `.woodpecker.yml`,
  `docker-compose.yml` (the sole grep hit is the word "purporting" in
  `openspec/specs/develop/spec.md:178`).
- **Closed dependency list**: `AGENTS.md:102-113` — packages outside it
  need a flagged amendment in the change that needs them, "the way every
  earlier addition was" (AGENTS.md:104-106).
- **`opentelemetry-api` is already installed transitively**: `fastapi`
  0.170.8 (`uv.lock:560`) and `mcp` 2.4.1 (`uv.lock:899`) both declare it,
  resolving to `opentelemetry-api 1.46.2` (`uv.lock:1001`). The API layer
  costs nothing to add; only the SDK and an exporter are new.
- **Entry points**: the control-plane HTTP service is created in
  `create_app` (`src/offtake/webapi/app.py:129`) and served by the programmatic
  uvicorn launcher (`src/offtake/webapi/server.py:34`); compose runs it as
  the `ui-api` service (`docker-compose.yml:168`). Outbound calls from this
  path use stdlib `urllib.request` (`src/offtake/orchestrators/airflow_api.py:18`,
  10 s timeout).
- **No dashboards/asset convention exists yet**; operator-facing deploy
  assets live under `deploy/` (`deploy/fixtures/`) and `config/caddy/`.
  Docs are a VitePress site with nav in `docs/www/.vitepress/config.ts`
  (e.g. `alerting` at :119, :150).

See proposal.md for motivation; the requirements live in
`specs/grafana-integration/spec.md` and `specs/opentelemetry-export/spec.md`.

## Goals / Non-Goals

**Goals:**

- Dashboards an operator can provision in one documented step, backed by a
  contract that makes metric renames an explicit, tested breaking change.
- Traces from the control plane flowing to an operator's collector via
  OTLP/HTTP, enabled purely by standard environment variables.
- A telemetry path that is off by default and cannot affect request
  handling, on or off.
- The amendment to AGENTS.md:102-113 written out precisely (packages,
  irreducible costs, runtime behavior).

**Non-Goals:**

- Shipping or configuring Grafana, Prometheus, Tempo, or a collector — all
  external; we ship assets and docs, the operator runs the stack.
- Delivering alerts to channels — that is `run-alerting` (dbt runs) and the
  sibling `add-control-plane-alert-delivery` (control-plane signals);
  this change only keeps dashboards consistent with the classification.
- OTLP metrics or logs — the sibling's Prometheus endpoint remains the one
  metrics surface; logs stay stdlib logging (see D6).
- Instrumenting Airflow, the runner, or CLI subprocesses — the control-plane
  HTTP service only.
- Importing the app via `opentelemetry-instrumentation-*` auto-instrumentors
  (see D3).

## Decisions

**D1: Grafana integration = shipped assets + a tested contract, not runtime
code.** Dashboards live under `deploy/grafana/dashboards/` with a
provisioning example beside them. Alternatives: (a) docs-only PromQL
snippets — rejected: not importable, drifts silently; (b) a new top-level
`grafana/` directory — rejected: `deploy/` is where operator-facing deploy
assets already live (`deploy/fixtures/`, `config/caddy/`), and one more
top-level dir fragments that convention. Grafana itself is external, so
everything this repo owns is files + docs.

**D2: The stability contract is enforced by a CI test, not by freezing
names.** A test extracts every metric identifier referenced in the shipped
dashboard JSON (the PromQL expressions) and asserts each exists in the
metrics registry owned by `add-control-plane-observability`; the spec
requirement makes a rename-without-dashboard-update a breaking change.
Alternative: a separate pinned manifest file that dashboards and the
registry both reference — rejected: it becomes a second source of truth
for metric names, which the sibling's registry already is. Trade-off: the
test couples this change's CI to the sibling's implementation detail (the
family names), but that coupling is exactly the contract we want to make
loud — a rename must fail CI until dashboards follow. Apply-order note:
the sibling must land first; its spec pins the family set by behavior, and
the exact identifiers are read from its registry, not re-specified here.

**D3: Dependency amendment — add `opentelemetry-sdk` and
`opentelemetry-exporter-otlp-proto-http`, hand-roll everything else.**

*Packages named for the amendment (AGENTS.md:102-113):*

- `opentelemetry-sdk==1.46.2` — pinned to match the already-locked
  `opentelemetry-api 1.46.2` (`uv.lock:1001`); declares
  `opentelemetry-semantic-conventions==0.67b2` and `opentelemetry-api==1.46.2`.
- `opentelemetry-exporter-otlp-proto-http==1.46.2` — declares
  `opentelemetry-proto==1.46.2`, `opentelemetry-exporter-otlp-proto-common`,
  `opentelemetry-exporter-otlp-common==0.67b2`,
  `opentelemetry-exporter-http-transport[requests]==0.67b2`,
  `googleapis-common-protos~=1.52`, `requests~=2.7`,
  `opentelemetry-sdk~=1.46.2` (dependency sets verified against PyPI
  metadata for these versions this session).
- Transitives that are new to the lock: `protobuf`, `requests`
  (`certifi` and `urllib3` are already in the lock at `uv.lock:173`,
  `uv.lock:1895`; Python 3.13 does not pull `charset-normalizer`).

*Why nothing stdlib covers this*: OTLP is a protobuf wire format over HTTP
(gzip-compressed, batch-encoded); the stdlib has no protobuf encoder and no
OTLP client. Trace context (contextvars-scoped spans, sampling, bounded
background batching) is likewise not stdlib territory. Note what is already
paid for: the OpenTelemetry **API** ships with fastapi/mcp — only the SDK
runtime and the exporter are genuinely new.

*What it costs:*
- **Image size/wheels**: ~4.6 MB of additional downloaded wheels, dominated
  by `protobuf` (3.8 MB wheel; sizes measured from PyPI this session).
  **Installed-in-image delta measured (task 3.2)**: `docker build -f
  Dockerfile.app` goes from 532,310,110 B (before the pin) to
  533,640,355 B (after) — **+1,330,245 B ≈ 1.3 MB** — and the base image
  itself from 532,303,582 B to 533,633,828 B (+1,330,246 B), the same
  layer. The installed delta is smaller than the download figure because
  the Airflow base already ships `requests` and `protobuf`; only the
  OpenTelemetry wheels are new to the image. Method: the base cannot
  rebuild on this checkout for a pre-existing, unrelated reason (its
  Python is 3.12 while `requires-python = ">=3.15"`), so the "after"
  image was built by the unmodified `Dockerfile.app` against
  `offtake-airflow:pinned-probe` — the exact base plus only the two
  pinned packages — which is precisely the layer the pin contributes.
- **Export configuration**: standard `OTEL_*` variables only (endpoint,
  protocol, headers, resource attributes), documented in
  `docs/opentelemetry.md` and the install env-var table.
- **Sampler policy**: default `parentbased_always_on` — the control plane
  is an admin/CI surface with low QPS, so always-on is affordable and
  keeps traces complete; overridable via the standard
  `OTEL_TRACES_SAMPLER`/`OTEL_TRACES_SAMPLER_ARG` variables.
- **Collector down**: the SDK's `BatchSpanProcessor` exports on a
  background thread with a bounded queue (default 2048 spans); when full,
  spans are dropped and the SDK logs the export failure — the request path
  never touches the exporter, and when `OTEL_EXPORTER_OTLP_ENDPOINT` is
  unset no provider, thread, or socket exists at all.

*Alternatives rejected*: `opentelemetry-exporter-otlp-proto-grpc` —
rejected, `grpcio` is a large compiled wheel and every collector that
serves OTLP/HTTP is sufficient for this use; `opentelemetry-instrumentation-fastapi`
(+ urllib/request instrumentors) — rejected, they pull further packages
while the integration we need is one ASGI middleware and one outbound
header-injection seam, hand-rolled against the API that is already
installed (same reasoning as the sibling's D3 hand-rolled exposition).

**D4: One module, initialized only at app creation when enabled.**
New `src/offtake/telemetry.py` at the package root (mirrors the sibling's
`metrics.py` placement, importable from `webapi` without cycles): builds
the `TracerProvider` + OTLP exporter, and installs the ASGI middleware and
outbound `traceparent` helper from `opentelemetry-api` propagation.
`create_app` calls it once; with the endpoint unset it is a no-op that
imports nothing heavy. Tests inject a fake in-process exporter — no test
ever opens a socket. Alternative: process-wide lazy global — rejected:
uvicorn launches one app per process here (`server.py:34`), so app
creation is the natural seam and keeps tests isolated.

**D5 (the fork): full OTLP export in this change; no "no-dependency
subset" phase.** Considered: (a) ship only W3C `traceparent`
propagation/generation in stdlib, defer export — rejected: traces nothing
can display are not an integration; an operator's Grafana gets no data and
the user's ask ("integration with Grafana and OpenTelemetry") lands half
delivered; (b) define a pluggable exporter interface with no shipped
exporter — rejected: speculative surface with no concrete implementation to
test, and the eventual OTLP implementation would still need the amendment,
so the fork would just delay the real decision. Trade-off accepted: this
change takes the flagged dependency (quantified in D3, ~4.6 MB wheels,
disabled by default) rather than shipping an integration with no
destination. If the amendment is rejected in review, the fallback is
dropping this change's OTel half whole — the Grafana half is independent
and dependency-free.

**D6: Metrics stay Prometheus-scrape; OTLP carries traces only.** Grafana
consumes metrics via a Prometheus datasource scraping `GET /api/metrics`
(sibling D4 auth) and traces via OTLP → collector → Tempo. Alternative:
dual-export metrics over OTLP — rejected: two pipelines for the same
series, extra export config and failure modes, and the sibling's endpoint
is the canonical, spec-pinned metrics surface.

**D7: Alert overlap with `add-control-plane-alert-delivery` is reference
only.** The dashboards mark panels per the alert-worthy classification
(their spec), but this change ships no alert rules and delivers nothing —
delivery of control-plane alerts to channels is that sibling's scope;
Grafana-side alerting is operator-side configuration built on the same
classification. Where an operator routes an alert-worthy signal through
Alertmanager or Grafana-side alerting, that routing **replaces** the
sibling's built-in delivery for the signal rather than complementing it —
pinned by the docs requirement's "Routing guidance prevents double-notify"
scenario and the `docs/grafana.md` task (reconciled from the sibling's
risk note, which deferred this wording here). The classification itself
stays single-sourced in `add-control-plane-observability`'s spec.
(Intersection tracked under Risks.)

## Risks / Trade-offs

- [The sibling's metric identifiers don't exist yet (its tasks are 0/N at
  time of writing), so dashboards can't be written against real names] →
  Apply-order dependency stated in the proposal: implement after
  `add-control-plane-observability` lands; read names from its registry;
  the D2 contract test fails loudly if it lands with different names than
  the dashboards assumed — dashboards follow the registry, never the other
  way, and any needed metric change is requested on that change's contract.
- [Dashboard JSON drifts from the exposition] → D2 contract test in CI;
  covered by the spec scenarios "Dashboards query only real metrics" and
  "Every exposed family has a panel".
- [Intersection with `add-control-plane-alert-delivery`: two consumers of
  the same alert-worthy classification could drift (dashboard thresholds
  vs delivered alert rules)] → classification stays single-sourced in the
  sibling's spec; dashboard threshold values are documented as examples
  pointing at the classification, not as an independent threshold source.
- [OTel dependency set grows or churns across versions] → exact pins in
  `pyproject.toml`/`uv.lock` the way `adopt-fastapi-stack` pinned the web
  stack (AGENTS.md:110-113); the amendment text in D3 is the record of
  what was approved.
- [Span attribute cardinality mirrors the sibling's label discipline] →
  span names use route templates (`request.scope["route"].path`), never raw
  paths; no usernames, run ids, or payloads as attributes — same bounding
  rule as the metric spec's "compile-time bounded" requirement.
- [Collector outage causes memory growth or latency] → bounded batch queue
  with drop-on-full (D3); spec requires collector-down and queue-full
  scenarios to complete with normal responses.
- [Hand-rolled ASGI middleware drifts from OTel HTTP semantic conventions]
  → attributes limited to what the spec requires (route, method, status),
  pinned by tests; adopting full semconv later is an implementation
  change, not a spec change.

## Migration Plan

Purely additive and off by default: deploy = normal release with no new
env vars (identical behavior); enable = set
`OTEL_EXPORTER_OTLP_ENDPOINT` (and optional standard `OTEL_*` tuning) for
the `ui-api` service in compose/Helm values, plus the documented scrape job
and dashboard provisioning for Grafana. Rollback = unset the variable /
remove the scrape job; no data migration, no API change. The AGENTS.md
dependency-list amendment lands in the same change as the pins.

## Open Questions

None — the fork (D5), auth (scrape uses the sibling's D4 bearer-token
model), alert overlap (D7), and apply-order dependency are resolved above;
collector-side deployment (which collector, which Tempo/Prometheus the
operator runs) is documented as examples, not owned by this repo.
