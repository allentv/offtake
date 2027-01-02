# Tasks

## 1. Guard probe access path

- [x] 1.1 Admit an unauthenticated `GET /api/health/ready` in
       `src/offtake/webapi/guard.py` (skip only the missing-identity 401 and
       the session permission check for that method/path with no resolved
       identity; every credential branch stays ahead of the carve-out) and
       verify with `uv run pytest -q tests/test_observability_routes.py` —
       the real-guard posture now reaches the handler instead of 401.

## 2. Tiered readiness body

- [x] 2.1 In `src/offtake/webapi/observability_routes.py`, serve the
       unauthenticated readiness body as `{"status": ...}` only (probe
       status codes unchanged: 200 ok/degraded, 503 unavailable) and the
       full `{"status", "checks"}` body when the guard established an
       identity; document `checks` as optional on the response model and
       verify with `uv run pytest -q tests/test_observability_routes.py`.

## 3. Tests for the new contract

- [x] 3.1 Replace the pinned `test_unauthenticated_readiness_is_rejected_with_no_dependency_detail`
       with unauthenticated contract tests: 200 with overall status and no
       `checks` when dependencies are healthy, 503 with overall status and
       no `checks` when a hard dependency probe fails, 200 `degraded` for an
       Airflow-only failure — verify via
       `uv run pytest -q tests/test_observability_routes.py`.
- [x] 3.2 Pin the unchanged halves: an authenticated admin session still
       gets the full per-dependency body, and an unauthenticated
       `GET /api/metrics` is still rejected 401 with no metric text —
       verify via `uv run pytest -q tests/test_observability_routes.py`.

## 4. Verification

- [x] 4.1 `uv run ruff check` and `uv run pyrefly check` report 0 errors and
       `uv run pytest -q tests/test_observability_routes.py tests/test_rbac_coverage.py tests/test_credentials_registry.py`
       is green (the RBAC and credential-registry pins for readiness/metrics
       stay untouched and passing).

## Workflow follow-up

- Archive the change (`openspec archive add-probe-readiness-access --yes`)
  and commit after the parent's review — not part of this change's tasks.
