# Observability

Liveness and readiness probes, and the Prometheus scrape for the control
plane — what each endpoint means, how a scraper authenticates, the full
metric set, and which signals to alert on. Stack topology:
[architecture.md](architecture.md); env-var tables:
[install.md](install.md); who may call what:
[authorization.md](authorization.md).

## Liveness vs readiness

Two probes, deliberately separate:

- **`GET /api/health` — liveness, public, constant.** Returns success
  without touching any dependency, even while the artifact store and
  Airflow are both unreachable, and needs no credentials (it is a public
  path). This is what `offtake doctor` maps to — restart loops and
  liveness checks should use it and probe nothing else.
- **`GET /api/health/ready` — readiness, admin-only, dependency-aware.**
  Checks three dependencies on every request and always reports each
  check individually alongside the overall status — never a bare success
  body.

| Check | Configured by | Probe |
|---|---|---|
| Artifact store | `OFFTAKE_ARTIFACTS_ROOT` | reachability of the configured root (filesystem path or `s3://` prefix) |
| Audit store | `OFFTAKE_AUDIT_DB` | the audit store — the control plane's metadata database — opens and answers a query |
| Airflow | `AIRFLOW_BASE_URL` | Airflow REST API reachability (bounded by the client's 10 s timeout, so a hanging Airflow cannot hang the probe) |

### Status semantics

| Overall status | HTTP | What it means operationally |
|---|---|---|
| `ok` | 200 | every dependency reachable — serve as normal |
| `degraded` | 200 | **only Airflow** failed: reads and writes still work, orchestration (schedules, runs) is impaired — keep the instance in the pool and fix Airflow |
| `unavailable` | 503 | artifact store **or** audit store failed: every read/write path is impaired (elsewhere the API answers `503 store_unavailable`) — take the instance out of rotation |

`degraded` is a 200 on purpose: ejecting the control plane from a load
balancer over an Airflow outage would trade a partially degraded service
for a fully unavailable one.

## Authenticating a scrape

Neither `/api/health/ready` nor `/api/metrics` is in `PUBLIC_PATHS`: an
unauthenticated request is rejected by the auth guard with the standard
401 `unauthorized` envelope, before any dependency status or metric data
is disclosed.

Both routes are undeclared in the permission map, and the guard fails
closed — undeclared routes demand `admin`. A machine-identity scrape
therefore needs two things:

1. **The credential's subject holds the `admin` role** (roles resolve
   fresh from server state on every request —
   [authorization.md](authorization.md)).
2. **The token carries a read scope** — `artifacts:read` or `agent:read`;
   either one satisfies these two GETs.

Issue the token with the `offtake credentials` CLI on any host that can
reach the credential store, or via `POST /api/credentials` (the raw token
is returned exactly once — issuance mechanics in [ci.md](ci.md)):

```bash
# compose is the canonical path — run it in the container that holds the store:
docker compose exec -T ui-api offtake credentials issue \
  --name prometheus --scope artifacts:read --subject offtake
# prints otk_<id>_<secret> once; --subject must be an admin subject
# (compose seeds `offtake` as admin on first boot)
```

Scrape it by hand:

```bash
curl -H "Authorization: Bearer otk_..." http://localhost:8080/api/metrics
# 200 — Prometheus text exposition
```

Prometheus sends the token natively — no proxy, header injection, or
sidecar needed:

```yaml
scrape_configs:
  - job_name: offtake
    metrics_path: /api/metrics
    authorization:
      type: Bearer
      credentials: otk_...
    static_configs:
      - targets: ["localhost:8080"]
```

`GET /api/health/ready` authenticates the same way — same
`Authorization: Bearer` header, different path.

## The metric set

Nine fixed families, each with `# HELP` and `# TYPE` lines:

| Metric | Type | Labels | What it counts / reflects |
|---|---|---|---|
| `offtake_http_requests_total` | counter | `method`, `status`, `route` | HTTP requests handled, by method, status, and route template |
| `offtake_dependency_check` | gauge | `dependency` | Latest readiness dependency check: 1 when the last evaluation passed, 0 when it failed — one series per check (artifact store, audit store, Airflow) |
| `offtake_store_unavailable_total` | counter | — | Requests answered with a 503 `store_unavailable` envelope |
| `offtake_approvals_pending` | gauge | — | Apply runs currently parked at pending-approval |
| `offtake_approvals_oldest_pending_seconds` | gauge | — | Age in seconds of the oldest pending approval |
| `offtake_develop_inflight` | gauge | — | Develop executor slots currently occupied |
| `offtake_develop_timeouts_total` | counter | — | Develop action deadline exceeded (504 `execution_timeout` raised) |
| `offtake_login_throttle_trips_total` | counter | — | Login and device requests rejected with a 429 `throttled` envelope |
| `offtake_audit_write_failures_total` | counter | — | Audit events dropped because the audit store write failed |

Cardinality is bounded at compile time: label values come only from
bounded vocabularies — `route` is the *matched route template* (or
`<unmatched>` when nothing matched), never a raw request path — so run
ids, usernames, and URL input can never turn into label values.

## Alert-worthy signals

Five families carry an `[alert-worthy]` marker at the end of their
`# HELP` line; the scrape shows the classification exactly where you read
it:

```
# HELP offtake_store_unavailable_total Requests answered with a 503 store_unavailable envelope. [alert-worthy]
# TYPE offtake_store_unavailable_total counter
```

The marked five: `offtake_dependency_check`,
`offtake_store_unavailable_total`,
`offtake_approvals_oldest_pending_seconds`,
`offtake_audit_write_failures_total`, `offtake_develop_timeouts_total`.
The other four (request counts, pending approvals, develop in-flight,
login throttle trips) are informational.

Suggested alert rules — every threshold below is operator-chosen, tune
them to your deployment:

| Signal | Expression |
|---|---|
| Store unreachable (503s being served now) | `rate(offtake_store_unavailable_total[5m]) > 0` |
| Readiness failing (any dependency) | `offtake_dependency_check == 0` |
| Approval age past threshold `S` seconds | `offtake_approvals_oldest_pending_seconds > S` |
| Audit write failure (events being dropped) | `rate(offtake_audit_write_failures_total[5m]) > 0` |
| Develop timeout storm (> `N` per minute) | `rate(offtake_develop_timeouts_total[5m]) * 60 > N` |

Built-in delivery for these five signals ships with the control plane
itself — the in-process evaluator pages through the run-alerting channels
([alerting.md](alerting.md#control-plane-alerts)). If you prefer routing
them through Prometheus/Alertmanager instead, disable the built-in
evaluator with `OFFTAKE_ALERTS_ENABLED=false`: alert routing *replaces*
built-in delivery rather than complementing it, so one condition pages
exactly once.

## Metrics reflect the last readiness evaluation

`offtake_dependency_check` reports the result of the **most recent**
readiness evaluation — the `/api/health/ready` handler's, plus the
control-plane alert evaluator's own in-process pass when it is enabled
([alerting.md](alerting.md#control-plane-alerts)) — while `/api/metrics`
performs no dependency probes of its own, so a scrape never blocks on a
hanging dependency and the exposition keeps rendering while one is down.
With the evaluator disabled the trade-off is stale-by-one: probe
`/api/health/ready` on the same interval you scrape `/api/metrics`, and
the metric lags by at most one interval — accepted, and plenty fresh for
alerting.

## No new runtime dependencies

The exposition is rendered by the standard library and served as
`text/plain; version=0.0.4` — no client library, agent, or sidecar is
required on the control plane to expose these metrics.
