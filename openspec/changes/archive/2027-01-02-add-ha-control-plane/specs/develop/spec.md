# Spec Delta

## MODIFIED Requirements

### Requirement: Execution is bounded by stated timeouts and per-identity serialization

Each invocation SHALL be bounded: compile 60 seconds, preview 120 seconds, freshness 120 seconds. On expiry the running dbt process SHALL be terminated and the caller SHALL receive the 504 error envelope with code `execution_timeout`. At most one execution per identity SHALL run concurrently (same-identity requests serialize within the timeout window), and total concurrent executions SHALL be bounded by the server.

#### Scenario: Slow preview times out

- **WHEN** a preview exceeds 120 seconds
- **THEN** the dbt process is terminated
- **AND** the response is the 504 error envelope with code `execution_timeout`

#### Scenario: Same user, two concurrent previews

- **WHEN** one developer sends two preview requests concurrently against their dev workspace
- **THEN** both complete without a warehouse single-writer lock error, serialized one after the other

#### Scenario: Different users proceed in parallel

- **WHEN** two developers send previews concurrently
- **THEN** both execute against their own workspaces without waiting on each other

#### Scenario: Same user, previews on different control-plane processes

- **WHEN** one developer sends two preview requests concurrently and they
  are handled by different control-plane processes sharing the same store
- **THEN** both complete without a warehouse single-writer lock error,
  serialized one after the other
