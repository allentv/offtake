# Design

## Context

The control plane is a FastAPI app (`src/offtake/webapi/app.py`) behind one
app-level guard (`src/offtake/webapi/guard.py`); `GET /api/health` is a
hardcoded 200 (`app.py:175-176`) and lives in `PUBLIC_PATHS`
(`webapi/auth.py:288`) because `offtake doctor` maps to it
(`openspec/specs/agent-access/spec.md:31`) and the authorization spec keeps
health public (`openspec/specs/authorization/spec.md:143`). Undeclared paths
fail closed to admin at the guard (`webapi/auth.py:292-296`), so new
endpoints need no guard changes to be protected. There is no metrics or
tracing surface anywhere in the repo. The concrete signals exist at known
seams: the store error handler (`app.py:95-96`, 503 `store_unavailable`),
the approval gate that returns `False` forever while pending
(`orchestrators/airflow.py:216-236`), the develop semaphore and timeout
raises (`develop.py:159-194`, `TIMEOUTS` at `develop.py:81`), the throttle
429s (`webapi/auth.py:41,79`), and the audit write-failure log paths
(`audit.py:155-165`). See proposal.md for motivation.

## Goals / Non-Goals

**Goals:**

- A liveness probe that stays trivial and a readiness probe that actively
  checks store, audit metadata DB, and Airflow.
- A scrapeable, bounded metric set covering the five known blind spots, in
  Prometheus text format.
- A spec-level classification of alert-worthy vs informational signals.
- Zero new runtime dependencies (closed list in AGENTS.md:102-113).

**Non-Goals:**

- Alert *delivery* for these signals (dbt-run alerting stays in
  `run-alerting`; operator alerting is Prometheus/Alertmanager-side, wired
  from the classification in the spec).
- Distributed tracing or log aggregation.
- Backup/recovery, HA, and the state migration of
  `add-durable-control-plane-state` — separate changes (see proposal).

## Decisions

**D1: Readiness is a new endpoint, `/api/health/ready`; `/api/health` is
untouched.** Alternatives: (a) make `/api/health` dependency-aware —
rejected: it is public, `offtake doctor` maps to it (agent-access spec), and
the authorization spec pins it public, so adding dependency detail would
either leak operational state unauthenticated or break `doctor`; (b) query
parameter on `/api/health` — rejected: same leak question, plus response
model ambiguity on a public contract. A separate path keeps the public
liveness contract byte-stable and gives probes an unambiguous choice.

**D2: Three-state readiness: `ok` (200) / `degraded` (200, Airflow only) /
`unavailable` (503, store or audit).** Alternative: any failed check → 503 —
rejected: an Airflow outage impairs orchestration but reads and writes still
serve, so ejecting the control plane from a load balancer would destroy
availability for a partially-degraded state. Store or audit failure already
degrades every read/write path (503 `store_unavailable`; audit is the
metadata DB), so those map to `unavailable`. `degraded` still surfaces via
the readiness body and the per-dependency metric, which is alert-worthy.

**D3: No new dependency — hand-rolled Prometheus text rendering.** The metric
set is small and fixed (7 families), so a ~100-line stdlib registry
(counters/gauges behind one `threading.Lock`, `# HELP`/`# TYPE` rendering)
is less than the integration cost of `prometheus-client`. Using that library
is the named alternative and would require a flagged amendment to the closed
dependency list (AGENTS.md:102-113); this design deliberately avoids the
amendment. A single new module `src/offtake/metrics.py` at the package root
so `audit.py`, `develop.py`, and `webapi/*` can all import it without cycles
(webapi already imports from the package root everywhere).

**D4: Auth model — rely on the fail-closed guard default; no
`PUBLIC_PATHS` change.** `/api/health/ready` and `/api/metrics` are left
undeclared in the permission map, which already routes undeclared paths to
admin (`webapi/auth.py:292-296`). Alternatives: public metrics (common on
internal networks — rejected: this repo fail-closes by design and the metric
set exposes approval backlog and throttle trips); a new metrics token env
var — rejected: unnecessary, machine-identity bearer tokens already
authenticate `Authorization` headers, and Prometheus scrape configs support
`authorization: type: Bearer` natively.

**D5: Collection topology — counters at the seams, gauges computed on
scrape, readiness results cached from the last evaluation.** Counters
increment in-process where the signal occurs: the `_store_error` handler
(`app.py:95`), the two 429 raises (`webapi/auth.py:41,79`), the audit
failure branches (`audit.py:155-165`), develop timeout raises
(`develop.py:194,207`), and a status-code hook in the existing http
middleware (`app.py:146`) for request totals labeled by method, status, and
route template (`request.scope["route"].path` — bounded, unlike raw paths).
Gauges are cheap on-demand computations: pending approvals and oldest age via
`approvals.list_records()` (`approvals.py:130` — one directory read), and
develop in-flight via an acquire/release counter wrapped around the existing
semaphore (`develop.py:159-194`; the semaphore itself exposes no occupancy).
Readiness results are stored from the most recent `/api/health/ready`
evaluation rather than re-probing dependencies inside `/api/metrics`, so a
scrape never blocks on a hanging Airflow and metrics keep rendering while a
dependency is down. Airflow probing reuses the existing authenticated
client's 10 s timeout (`airflow_api.py:35`); store and audit probes are
local stat/query operations.

**D6: Alert-worthiness is carried in `# HELP` text.** The spec classifies
five alert-worthy families; marking them in the exposition's HELP line makes
the classification visible exactly where operators encounter the metrics
(scrape output), and is testable, without building any alert-delivery
plumbing. Alternative: a separate `offtake_alertworthy{metric=...}` info
metric — rejected: redundant series carrying the same constant.

**D7: Routes and response models live in the new route module, not
`models.py`.** The repo pattern for route-specific models is
`develop_routes.py` (its docstring notes `models.py` is held under the
500-line budget); the readiness/metrics response models follow that
pattern. New files: `metrics.py`, `webapi/observability_routes.py` — both
well under the 500-line budget (`tests/test_file_lengths.py`).

## Risks / Trade-offs

- [Hand-rolled exposition drifts from the Prometheus format] → The format
  is four line shapes (`# HELP`, `# TYPE`, `<name> {labels} <value>`); pin
  exact expected output in tests, which is easier to review than a
  library's.
- [Readiness latency when Airflow hangs] → Each probe is bounded by the
  existing 10 s client timeout; liveness (`/api/health`) never probes
  anything, so orchestrator restart loops are unaffected.
- [Metrics reflect the last readiness evaluation, which can be stale] → The
  scrape config documented alongside the metric set probes
  `/api/health/ready` on the same interval as `/api/metrics`; stale-by-one
  interval is acceptable for alerting and keeps scrapes non-blocking.
- [`add-durable-control-plane-state` moves the audit store onto
  `$OFFTAKE_ARTIFACTS_ROOT`] → The audit check may later collapse into the
  store check; both stay named in the readiness contract for now, and the
  spec names the backend by env var, not by physical location, so the
  migration needs no spec change here.
- [Per-request counter overhead on the hot path] → One lock acquisition of
  a few nanoseconds per counter increment; contention is negligible for a
  control-plane request rate.

## Migration Plan

Purely additive: no config, no dependency, no contract changes to existing
endpoints. Deploy = normal release; rollback = revert. Operators opt into
scraping `GET /api/metrics` and probing `GET /api/health/ready` with an
admin-grade token.

## Open Questions

None — scrape authentication (machine-identity bearer token, D4) and probe
semantics (D1/D2) are settled above; alert thresholds are operator-side
configuration derived from the spec's classification, not code.
