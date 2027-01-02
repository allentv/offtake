# control-plane-observability Specification

## Purpose

Make the control plane observable to an operator: separate liveness from
dependency-aware readiness probes (artifact store, audit metadata DB,
Airflow), expose a bounded Prometheus metric set covering the failure
signals an operator cannot currently see, and classify which of those
signals are alert-worthy.

## Requirements

### Requirement: Liveness and readiness are separate probes

The system SHALL keep `GET /api/health` a constant liveness probe that
returns success without touching any dependency, and SHALL provide dependency
awareness at a separate readiness endpoint `GET /api/health/ready`.

#### Scenario: Liveness stays constant and public

- **WHEN** a client requests `GET /api/health` while the artifact store and
  Airflow are both unreachable
- **THEN** the response is 200 with a success status and no dependency
  detail, without requiring authentication

#### Scenario: Readiness reports dependency detail

- **WHEN** a client requests `GET /api/health/ready`
- **THEN** the response reports each dependency check individually with an
  ok or error result plus an overall status, and is never a bare success
  body

### Requirement: Readiness checks the control plane's dependencies

`GET /api/health/ready` SHALL check reachability of the artifact store
configured by `OFFTAKE_ARTIFACTS_ROOT`, availability of the audit store at
`OFFTAKE_AUDIT_DB` (the control plane's metadata database), and reachability
of the Airflow API at `AIRFLOW_BASE_URL`. The overall status SHALL be `ok`
(200) when every check passes, `degraded` (200) when only Airflow fails, and
`unavailable` (503) when the store or audit store fails.

#### Scenario: All dependencies healthy

- **WHEN** the artifact store, audit store, and Airflow API are all
  reachable
- **THEN** readiness responds 200 with overall status `ok` and each named
  check reporting ok

#### Scenario: Artifact store unreachable

- **WHEN** the artifact store at the configured root cannot be reached
- **THEN** readiness responds 503 with overall status `unavailable` and the
  store check reporting the failure

#### Scenario: Audit store unreachable

- **WHEN** the audit store database cannot be opened or queried
- **THEN** readiness responds 503 with overall status `unavailable` and the
  audit check reporting the failure

#### Scenario: Airflow unreachable

- **WHEN** the artifact store and audit store are healthy but the Airflow
  API does not respond
- **THEN** readiness responds 200 with overall status `degraded` and the
  Airflow check reporting the failure

### Requirement: The metrics endpoint serves Prometheus exposition

The system SHALL serve `GET /api/metrics` returning the Prometheus text
exposition format with a `# HELP` and `# TYPE` line for every metric family
it exposes.

#### Scenario: Authenticated scrape returns exposition

- **WHEN** an authenticated client requests `GET /api/metrics`
- **THEN** the response is 200 in Prometheus text format and every metric
  family carries `# HELP` and `# TYPE` lines

### Requirement: The metric set is named and bounded

The system SHALL expose a fixed, named set of metric families, and SHALL NOT
derive label values from run identifiers, usernames, request paths, or other
unbounded input, so the cardinality of every metric is bounded at
compile time.

#### Scenario: Stable metric families

- **WHEN** the metrics endpoint is scraped after varied traffic (many
  distinct runs, users, and request paths)
- **THEN** the response contains exactly the named metric families and no
  label value derived from a run id, username, or raw request path

### Requirement: Metrics reflect the operational failure signals

The metric set SHALL cover: HTTP request counts by method and status;
per-dependency readiness results; artifact-store `store_unavailable` 503
responses; pending approval count and oldest pending approval age; develop
in-flight usage and develop execution timeouts; login attempt-throttle trips;
and audit write failures. Each metric SHALL update when its underlying
signal occurs.

#### Scenario: Store failure counted

- **WHEN** a store read fails and is answered with a 503
  `store_unavailable` envelope
- **THEN** the store-unavailable counter increments by one

#### Scenario: Approval queue observed

- **WHEN** apply runs are parked at `pending-approval` by the approval gate
- **THEN** the pending-approvals gauge reports their count and the oldest
  pending age reflects how long the oldest has been waiting

#### Scenario: Develop saturation observed

- **WHEN** develop requests occupy executor slots or exceed their action
  timeout and return 504 `execution_timeout`
- **THEN** the develop in-flight gauge and the develop-timeout counter
  reflect the occupancy and the timeout

#### Scenario: Login throttle trip counted

- **WHEN** the failed-attempt limiter rejects a login or device request with
  429 `throttled`
- **THEN** the throttle-trip counter increments by one

#### Scenario: Audit write failure counted without failing the request

- **WHEN** an audit event write fails and the originating request still
  completes with its normal response
- **THEN** the audit-write-failure counter increments by one

#### Scenario: Readiness results exposed as metrics

- **WHEN** the readiness endpoint evaluates its dependency checks
- **THEN** the per-dependency check results are available in the metrics
  output reflecting the most recent evaluation

### Requirement: Alert-worthy signals are classified

Metrics whose failure conditions warrant operator alerting SHALL be marked
as alert-worthy in their `# HELP` text. The alert-worthy set is: failed
dependency readiness checks, `store_unavailable` responses, approvals pending
beyond an operator-chosen age threshold, audit write failures, and develop
execution timeouts. All other exposed metrics are informational.

#### Scenario: Alert-worthy metrics identifiable from a scrape

- **WHEN** an operator reads the `# HELP` lines of the alert-worthy metric
  families
- **THEN** each of them carries an alert-worthy marker identifying it as
  such

#### Scenario: Informational metrics unmarked

- **WHEN** an operator reads the `# HELP` lines for request counts, develop
  in-flight usage, and login throttle trips
- **THEN** none of them carries the alert-worthy marker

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
