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
