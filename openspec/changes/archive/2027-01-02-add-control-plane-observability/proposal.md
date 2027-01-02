# Proposal

## Why

An operator running the stack cannot tell whether the control plane is
actually functioning: `GET /api/health` is a hardcoded `{"status": "ok"}`
(`src/offtake/webapi/app.py:175-176`) that reports nothing about the
artifact store, the audit store, or Airflow, and there is no metrics surface
at all — zero hits for `prometheus|metrics|opentelemetry|tracing|scrape`
across `docs/*.md`, `openspec/specs/`, `.woodpecker.yml`, and
`docker-compose.yml`. Meanwhile the failure signals an operator most needs
exist only as log lines: store reads failing closed to a 503
`store_unavailable` envelope (`src/offtake/webapi/app.py:95-96`), apply runs
parked at `pending-approval` indefinitely by the fail-closed
`await_approval` gate (`src/offtake/orchestrators/airflow.py:155,204-236`),
develop executor saturation (`OFFTAKE_DEVELOP_SLOTS` default 2,
60/120 s action timeouts — `src/offtake/develop.py:71-72,81`), login
attempt-throttle trips (`429 throttled`, `src/offtake/webapi/auth.py:41,79`;
limits at `src/offtake/auth.py:34-35`), and audit events silently dropped on
write failure (`src/offtake/audit.py:155-165`).

## What Changes

- **Liveness stays as-is.** `GET /api/health` remains a public, constant
  liveness probe (it is in `PUBLIC_PATHS`,
  `src/offtake/webapi/auth.py:288`, and `offtake doctor` maps to it —
  `openspec/specs/agent-access/spec.md:31`). No behavior change.
- **Add readiness with real dependency checks.** New
  `GET /api/health/ready` actively checks the three dependencies the control
  plane cannot serve without — the artifact store (`OFFTAKE_ARTIFACTS_ROOT`),
  the audit store (`OFFTAKE_AUDIT_DB`, the control plane's SQLite metadata
  database), and the Airflow API (`AIRFLOW_BASE_URL`,
  `src/offtake/orchestrators/airflow_api.py:27-28`) — and reports
  per-dependency results plus an overall status. It is NOT public: the
  fail-closed guard default makes it admin-only, so dependency detail never
  leaks unauthenticated.
- **Add a bounded metrics surface.** New `GET /api/metrics` serving
  Prometheus text exposition over a named, fixed metric set covering: HTTP
  request counts, per-dependency health-check results, `store_unavailable`
  503s, pending approvals (count + oldest pending age), develop in-flight
  usage and timeouts, login throttle trips, and audit write failures. Label
  sets are bounded (no run ids, usernames, or raw paths as labels).
- **No new runtime dependencies.** The exposition format is rendered from
  stdlib primitives — the approved dependency list in `AGENTS.md` is closed
  and this change does not request an amendment (no `prometheus-client`).
- **Specify which signals are alert-worthy** versus informational, so an
  operator knows what to wire to a pager; alert *delivery* for dbt runs stays
  in `run-alerting`, which is untouched.

## Capabilities

### New Capabilities

- `control-plane-observability`: operator-facing runtime visibility of the
  control plane itself — liveness vs readiness semantics, dependency checks
  (store / audit metadata DB / Airflow), the bounded scrape metric set, and
  the alert-worthy classification of those signals.

  Framing decision: this is a new capability, not an extension of the two
  nearby ones. `run-monitoring`'s purpose is analytics engineers debugging
  dbt runs from the browser (jobs/run history UI), and `run-alerting`'s is
  notifying channels when dbt runs fail or freshness thresholds are violated
  (`openspec/specs/run-alerting/spec.md` Purpose). Neither owns the
  operational health of the control-plane process and its dependencies, and
  this change must not modify any existing capability's behavior spec.

### Modified Capabilities

(none — additions only; `api-docs` coverage of the new routes is satisfied
by the generated OpenAPI document, and the auth guard already fail-closes
undeclared paths to admin.)

## Impact

- **Code**: new routes in `src/offtake/webapi/app.py` (or a sibling route
  module), one new small metrics module (500-line file budget), and counter
  seams at the existing failure points (store error handler, throttle
  rejection, `audit.emit` failure log, develop slot acquire/timeout,
  approval queue listing).
- **API**: two new endpoints; `/api/health`, `/api/version`, and
  `/api/openapi.json` contracts unchanged.
- **Dependencies**: none added.
- **Related changes (not bundled)**: `add-durable-control-plane-state`
  moves approvals, roles, credentials, and the audit trail onto
  `$OFFTAKE_ARTIFACTS_ROOT` — the readiness probes and metrics described
  here observe that same backend and simplify once it lands. Backup/recovery
  and HA are separate changes and out of scope.
