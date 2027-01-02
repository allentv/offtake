# Spec Delta

## MODIFIED Requirements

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
