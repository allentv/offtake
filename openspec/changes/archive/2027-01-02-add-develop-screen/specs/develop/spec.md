# Spec Delta

## ADDED Requirements

### Requirement: The Develop screen runs explicit actions through the ratified endpoints

The control-plane UI SHALL provide a Develop screen at `/develop`, reachable
from the primary navigation for any authenticated user. The screen SHALL
accept an exact node name and SHALL execute each action explicitly through
`POST /api/develop/compile`, `POST /api/develop/preview`, or
`POST /api/develop/freshness` — the ratified contracts and their bounds,
with no additional execution surface.

#### Scenario: Deep link preselects the node

- **WHEN** a browser URL pointing directly at `/develop?node=<name>` is loaded
- **THEN** the node-name input is prefilled with `<name>` and the screen is
  otherwise intact

#### Scenario: Editing inputs does not execute

- **WHEN** the user types or replaces the node name or limit without running
  an action
- **THEN** no execution request is sent

### Requirement: Compile renders compiled SQL with its context

When the user runs Compile, the screen SHALL show the response's compiled
SQL with a copy affordance, the environment used, and the reported duration.

#### Scenario: Successful compile

- **GIVEN** a node name that compiles
- **WHEN** the user runs Compile
- **THEN** the screen shows the compiled SQL, the response's environment,
  and the reported duration

### Requirement: Preview renders rows with truncation visible

When the user runs Preview, the screen SHALL accept a limit bounded 1–1000
(default 100) and SHALL show the returned rows, `row_count`, the reported
duration, and — when `truncated` is true — a visible marker that the sample
was cut short. An empty result renders the app's empty state, not a blank
table.

#### Scenario: Bounded preview renders its sample

- **WHEN** the user runs Preview with a limit against a node with rows
- **THEN** the screen shows the returned rows, `row_count`, and the duration

#### Scenario: Truncation is visible

- **GIVEN** a preview whose response has `truncated: true`
- **WHEN** the response renders
- **THEN** the screen shows a truncation marker alongside the row count

### Requirement: Freshness renders per-source status

When the user runs Freshness, the screen SHALL accept an optional source
name — blank means all sources — and SHALL show one row per result with its
source name, pass/warn/error status, and the reported duration.

#### Scenario: Freshness over all sources

- **GIVEN** the source-name input left blank
- **WHEN** the user runs Freshness
- **THEN** the request carries no source selector and the screen shows one
  row per returned result with its status

#### Scenario: One source selected

- **WHEN** the user fills a source name and runs Freshness
- **THEN** only that source's result is requested and rendered

### Requirement: The Develop screen renders dbt failures as data and envelopes as errors

The screen SHALL distinguish the two contract shapes: a 200 response with
`ok: false` renders its structured `errors` inline as the action's result
(node and message per entry) without navigation or reload, while any error
envelope (400, 401, 403, 404, 413, 504) renders through the app's
error-status convention with a retry affordance.

#### Scenario: dbt compile failure is data, not an error state

- **WHEN** the compile endpoint answers 200 with `ok: false` and `errors`
- **THEN** the screen lists each failing node and message as the action's
  result, and the URL does not change

#### Scenario: Viewer receives a retryable permission error

- **GIVEN** a session below developer role
- **WHEN** the user runs any action
- **THEN** the screen shows the 403 error status with retry, and no further
  execution is attempted until the user retries

#### Scenario: Timeout is reported as such

- **WHEN** an execution exceeds its bound and the endpoint answers 504
  `execution_timeout`
- **THEN** the screen shows the timeout error status with retry

### Requirement: The Develop screen does not storm the bounded executor

The screen SHALL send at most one execution request per action at a time: a
new action supersedes any in-flight request of the same action, and a stale
response SHALL NOT overwrite newer results.

#### Scenario: Stale response cannot clobber a newer result

- **GIVEN** an in-flight preview and a second preview started after it
- **WHEN** the first response arrives after the second
- **THEN** the displayed result is the second preview's, not the first's

### Requirement: The Develop screen offers only read-only actions

The screen SHALL offer only compile, preview, and freshness controls. It
SHALL offer no control that triggers a build, run, or any other dbt
invocation, matching the server-side bound that only the three endpoints
execute dbt.

#### Scenario: No build or run control exists

- **WHEN** the Develop screen is rendered
- **THEN** its action controls are exactly compile, preview, and freshness,
  with nothing that starts a job run or build
