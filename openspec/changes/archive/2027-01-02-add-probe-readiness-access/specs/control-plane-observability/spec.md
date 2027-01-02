# Spec Delta

## ADDED Requirements

### Requirement: Readiness admits an unauthenticated orchestrator probe

An unauthenticated `GET /api/health/ready` SHALL be admitted by the API
guard and answered with the probe status codes — 200 for overall `ok` or
`degraded`, 503 for `unavailable` — carrying the overall status only, never
per-dependency detail. Any credential presented on that path still
authenticates and authorizes as a guarded route, and an authenticated
caller receives the full body with every dependency check.

#### Scenario: Unauthenticated readiness probe answered with status codes

- **WHEN** a client requests `GET /api/health/ready` without credentials
- **THEN** the response carries the overall status with the probe status
  code (200 for `ok` or `degraded`, 503 for `unavailable`) and contains no
  per-dependency check detail

#### Scenario: Authenticated readiness keeps full dependency detail

- **WHEN** an authenticated client holding the required permission requests
  `GET /api/health/ready`
- **THEN** the response carries the overall status plus each dependency
  check with its ok or error result

### Requirement: Metrics require authentication

`GET /api/metrics` SHALL NOT be a public path: unauthenticated requests are
rejected by the API guard before any metric data is disclosed.

#### Scenario: Unauthenticated metrics scrape rejected

- **WHEN** a client requests `GET /api/metrics` without credentials
- **THEN** the request is rejected by the auth guard and no metric data is
  returned

## REMOVED Requirements

### Requirement: Readiness and metrics require authentication

**Reason**: Split into the two requirements above. A kubelet HTTP probe
cannot authenticate, so readiness can no longer demand credentials; the
metrics half keeps its behavior verbatim under its own requirement.

**Migration**: Unauthenticated `GET /api/health/ready` requests are
answered with the probe status contract (200/503, overall status only)
instead of 401; `GET /api/metrics` keeps requiring authentication exactly
as before.
