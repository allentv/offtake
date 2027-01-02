# k8s-deployment Specification Delta

## ADDED Requirements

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
