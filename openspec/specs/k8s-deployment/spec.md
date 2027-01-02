# k8s-deployment Specification

## Purpose

Declare the Offtake control plane onto a Kubernetes cluster with Helm
as a production deployment: one install — pointed at operator-provided
object-store, database, and warehouse connections — produces a working
platform behind a single entrypoint (Service and optional Ingress with
TLS), the deployment itself persists no state anywhere, credentials
exist only as secrets with no shipped defaults, and the chart's
rendered output is validated mechanically before any cluster sees it.

## Requirements

### Requirement: One install yields a working stack behind a single entrypoint

`helm install` with values supplying the object-store and database
connections SHALL deploy all control-plane components — proxy, Airflow
webserver and scheduler, control-plane API — and expose exactly one
entrypoint through which the control-plane UI, the API, proxied docs,
and the Airflow UI are reachable, as a Service and, when enabled
through values, as an Ingress with TLS. Install without required
connection configuration SHALL fail with an actionable message naming
what is missing.

#### Scenario: Install with configured services

- **WHEN** the chart is installed with values pointing at reachable
  object-store and database services and workloads become ready
- **THEN** a single service endpoint serves the control-plane UI
- AND the API responds through that same entrypoint
- AND the Airflow UI is reachable through it under its path prefix

#### Scenario: Missing connection configuration

- **WHEN** the chart is installed without a required connection value
- **THEN** installation fails with an error naming the missing value

#### Scenario: Edge exposure with TLS

- **WHEN** values enable the Ingress with a host and TLS configuration
- **THEN** the rendered output contains the Ingress routing that host
  to the proxy with TLS configured
- AND the same application entrypoint serves the UI over HTTPS at that
  host

### Requirement: Configuration flows through chart values without credentials in manifests

Every deployment knob — external service endpoints, credentials,
replica counts, resource requests/limits, component images, and the
`OFFTAKE_*` / `AIRFLOW_*` environment compose exposes — SHALL be
settable through chart values, SHALL propagate to the component that
consumes it, and SHALL render into Secrets or Secret references for
credentials, with no credential defaults shipped by the chart —
rendered manifests SHALL NOT contain literal credential values.

#### Scenario: Overriding a credential via values

- **WHEN** the chart is rendered with a credential supplied through
  values
- **THEN** the credential reaches the consuming component via a
  Secret reference
- AND the rendered manifests contain no literal value

#### Scenario: Default rendering contains no secrets

- **WHEN** `helm template` renders the chart with default values
- **THEN** no manifest embeds a literal password or access key

#### Scenario: Component scale is values-driven

- **WHEN** values raise the replica count of a stateless component
- **THEN** the rendered workload for that component carries the new
  replica count

### Requirement: The deployment persists no state

The chart SHALL provision no PersistentVolumeClaims or other durable
volumes: run state, snapshots, and artifacts SHALL be served from the
configured object store, Airflow's history from the configured
database, and warehouse data from the operator's database — with
pod-local scratch storage permitted only for caches that are
rebuildable. Restarting control-plane pods SHALL NOT lose runs,
snapshots, or catalog state.

#### Scenario: Default render contains no persistent volumes

- **WHEN** `helm template` renders the chart with default values
- **THEN** the output contains no PersistentVolumeClaim

#### Scenario: State survives control-plane restarts

- **WHEN** control-plane pods restart while the configured object store
  and database retain their data
- **THEN** run history, run detail, and the catalog endpoint still
  serve previously persisted state

#### Scenario: Operational state survives rescheduling

- **WHEN** the control-plane pod restarts or is rescheduled while the
  configured object store retains its data
- **THEN** role assignments, machine credentials, device grants, audit
  events, and approval records are all still present, served from the
  configured object store
- AND no component needs a shared volume for two of them to observe the
  same record

### Requirement: Rendered output is validated before deployment

The chart SHALL pass `helm lint` and SHALL render deterministically via
`helm template`, and CI SHALL run both on every change — a chart change
that fails lint or stops rendering is a build failure.

#### Scenario: CI validates the chart

- **WHEN** the pipeline runs against a change touching the chart
- **THEN** `helm lint` succeeds
- AND `helm template` produces output without error

#### Scenario: Deterministic rendering

- **WHEN** `helm template` runs twice with identical values
- **THEN** both runs produce identical manifests

### Requirement: Install, upgrade, and uninstall are declarative lifecycle operations

The chart SHALL support `helm upgrade` applying configuration changes
to a live release and `helm uninstall` removing the release's
resources, and SHALL NOT modify or retain data in the
operator-provided external services during either operation.

#### Scenario: Upgrade applies a values change

- **WHEN** the release is upgraded with a changed value consumed by a
  workload
- **THEN** the workload's rendered configuration reflects the new value
  without reinstalling the release

#### Scenario: Uninstall leaves external data untouched

- **WHEN** the release is uninstalled
- **THEN** the chart's resources are removed from the cluster
- AND the configured object store, database, and warehouse and their
  data remain unmodified

### Requirement: The runner is invokable on demand in-cluster

The dbt runner image SHALL be invokable as a one-shot in-cluster job
equivalent to the compose `docker compose run runner` contract, using
the same environment configuration as the rest of the stack — including
the configured warehouse — so CI pipelines can execute dbt work against
the operator's warehouse without cluster-internal scaffolding.

#### Scenario: One-shot build against the configured warehouse

- **WHEN** the runner is invoked through the chart's documented
  mechanism with warehouse and object-store configuration present
- **THEN** it executes a build against the configured warehouse
- AND the run's artifacts land in the object store under the standard
  state layout
- AND the job terminates when complete

### Requirement: Control-plane replicas default to the high-availability minimum

The chart SHALL default `uiApi.replicaCount` to 2 and SHALL keep the
count values-driven. The safe minimum is defined as: correctness holds
at any replica count ≥ 1 (phase 1's shared-state guarantee), while a
highly available install runs at least 2 replicas so that one can be
unavailable — disruption or rollout — while another serves. A
single-replica install SHALL remain fully supported and SHALL be
documented as not highly available.

#### Scenario: Default render is two-replica

- **WHEN** `helm template` renders the chart with default values
- **THEN** the ui-api Deployment carries `replicas: 2`

#### Scenario: Replica count overridden through values

- **WHEN** values set `uiApi.replicaCount` to 3
- **THEN** the rendered ui-api Deployment carries 3 replicas

#### Scenario: Single-replica install remains supported

- **WHEN** values set `uiApi.replicaCount` to 1
- **THEN** the rendered ui-api Deployment carries 1 replica
- AND the install works with no behavior change beyond forgoing
  high availability

### Requirement: Voluntary disruptions never take the control plane fully offline

Whenever the chart renders the control plane with 2 or more ui-api
replicas, it SHALL render a PodDisruptionBudget selecting the ui-api
pods that keeps at least one replica available during voluntary
disruptions (node drain, cluster upgrade, eviction). With a single
ui-api replica the chart SHALL render no PodDisruptionBudget, so a
lone replica never blocks cluster maintenance.

#### Scenario: Default render contains a disruption budget

- **WHEN** `helm template` renders the chart with default values
- **THEN** a PodDisruptionBudget selecting the ui-api pods is rendered
- AND it requires at least one available ui-api replica

#### Scenario: Drain keeps a replica serving

- **GIVEN** an install running two ui-api replicas
- **WHEN** a voluntary disruption evicts one ui-api pod while the
  budget is in effect
- **THEN** at least one ui-api pod remains available to serve the
  single entrypoint

#### Scenario: Single-replica render contains no budget

- **WHEN** `helm template` renders the chart with
  `uiApi.replicaCount: 1`
- **THEN** no PodDisruptionBudget is rendered for ui-api

### Requirement: Rollout readiness gates traffic to dependency-ready replicas

The ui-api Deployment SHALL roll out with `maxUnavailable: 0` and
`maxSurge: 1`, so a rollout never reduces the number of ready replicas.
A replica SHALL be considered ready to receive traffic only when the
dependency-aware readiness endpoint defined by the
`control-plane-observability` capability (`GET /api/health/ready`)
answers 200 — not merely when the process answers liveness. Readiness
semantics and access rules are owned by that capability and are not
re-specified here.

#### Scenario: Default rollout never drops ready replicas

- **WHEN** `helm template` renders the chart with default values
- **THEN** the ui-api Deployment's rolling-update strategy sets
  `maxUnavailable` to 0 and `maxSurge` to at least 1

#### Scenario: Replica with unavailable dependencies receives no traffic

- **GIVEN** a ui-api pod whose artifact store is unreachable
- **WHEN** the orchestrator evaluates that pod's readiness
- **THEN** the readiness endpoint reports `unavailable` (503) as
  defined by `control-plane-observability`
- AND the pod is not sent requests through the service entrypoint

#### Scenario: Dependency-ready replica joins the entrypoint

- **GIVEN** a newly started ui-api pod whose readiness endpoint
  reports 200
- **WHEN** the orchestrator evaluates that pod's readiness
- **THEN** the pod receives requests through the single entrypoint

### Requirement: Terminating replicas drain before exit

On termination (rollout, scale-down, eviction) a ui-api replica SHALL
stop accepting new requests, complete the requests already in flight —
including their audit appends — and exit within the configured
termination grace period, while the remaining replicas keep serving. An
execution interrupted past the grace period SHALL be recovered through
cross-process leases so no workspace is ever used by two replicas
concurrently.

#### Scenario: In-flight request completes during a rollout

- **WHEN** a rolling update terminates a replica while it is serving a
  request
- **THEN** that request completes and its audit event is durable in
  the shared store before the pod exits
- AND other requests continue to be served by the remaining ready
  replica

#### Scenario: Interrupted long execution recovers without overlap

- **GIVEN** a replica terminated in the middle of a long develop
  execution
- **WHEN** the termination grace period has passed and the execution's
  cross-process lease expires
- **THEN** a later request for that identity can acquire the lease
- And at no time do two processes run that identity's execution against
  one workspace concurrently

### Requirement: Two replicas demonstrably serve one state

The change SHALL ship a repeatable acceptance check that runs two
ui-api replicas against one shared store and proves shared state with
named, deterministic steps: a session established through replica A
authenticates a request sent directly to replica B; an approval decided
through one replica is observed through the other; audit events
appended through both replicas pass chain verification; and every check
still passes after one replica is rolled.

#### Scenario: Session established on one replica authenticates on the other

- **WHEN** a user signs in through replica A and then sends an
  authenticated request directly to replica B
- **THEN** the request is authorized rather than rejected as
  unauthenticated

#### Scenario: Approval decided on one replica observed on the other

- **WHEN** a pending approval is decided through replica A
- **THEN** a run-detail read served by replica B reports the recorded
  decision

#### Scenario: Audit chain spans both replicas

- **WHEN** audit events are appended through both replicas in an
  interleaved sequence
- **THEN** `offtake audit verify` exits 0 over a strictly increasing,
  contiguous chain

#### Scenario: Render assertions are part of the acceptance

- **WHEN** the acceptance runs `helm template` against the chart
- **THEN** it asserts the default replica count, the
  PodDisruptionBudget, the rollout strategy, and the readiness path
  before exercising the live checks

#### Scenario: Acceptance survives a replica roll

- **WHEN** one replica is rolled and the cross-replica checks are
  repeated against the replacement
- **THEN** all checks pass unchanged
