# Proposal

## Why

Kubernetes kubelet HTTP probes cannot authenticate: probe `httpHeaders` accept
only literal strings, so the pinned contract — unauthenticated
`GET /api/health/ready` rejected with 401 — makes the readiness endpoint
unusable as a probe target, and the HA phase-2 chart probes exactly
`/api/health/ready` (design D3, task 3.1: land an orchestrator-probe access
path in the capability that owns the endpoint's auth rules).

## What Changes

- `GET /api/health/ready` admits **unauthenticated** requests at the guard and
  answers with the probe status codes: 200 for overall `ok`/`degraded`, 503
  for `unavailable` — a kubelet needs only the code.
- Tiered body: an unauthenticated caller receives the overall status only
  (`{"status": ...}`, no per-dependency `checks`, whose error strings can
  carry internal endpoints); an authenticated caller keeps today's full body
  with every dependency check.
- Any credential presented on the readiness path still authenticates exactly
  as before (bad bearer → 401, missing scope → 403, non-admin session → 403);
  only the credential-less request changes.
- `GET /api/metrics` authentication is **unchanged**: admin/read-scope, and
  unauthenticated scrapes are still rejected by the guard with 401.
- The readiness status semantics stay untouched: 200 `ok`, 200 `degraded`
  (Airflow-only failure), 503 `unavailable` (store or audit store failure).

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `control-plane-observability`: the requirement "Readiness and metrics
  require authentication" is split — metrics keep requiring authentication,
  readiness gains an unauthenticated probe access path with a tiered body; the
  readiness-reporting scenario is scoped to authenticated callers so the
  status-only probe body is spec-conformant.

## Impact

- Code: `src/offtake/webapi/guard.py` (probe carve-out in the 401/permission
  sequence), `src/offtake/webapi/observability_routes.py` (tiered readiness
  body by established identity; response model documents the optional
  `checks`).
- Tests: `tests/test_observability_routes.py` (replace the pinned 401
  rejection with 200/503 unauthenticated contract tests; keep metrics 401);
  RBAC/credential-registry tests keep pinning readiness as undeclared →
  admin for sessions and read-scoped for bearers — unchanged.
- Out of scope: `GET /api/metrics` auth, the three dependency probes'
  status semantics, charts, docs.
