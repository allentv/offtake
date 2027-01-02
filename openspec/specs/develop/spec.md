# develop Specification

## Purpose

Give developers a bounded server-side develop loop — compile one node, preview its rows, refresh source freshness — executed inside the stack with stack-side warehouse credentials, landing in the caller's own dev workspace, under developer authorization.

## Requirements

### Requirement: Compile executes one selected node server-side

`POST /api/develop/compile` SHALL accept a JSON body `{"select": "<node name>"}` and execute dbt's compile for exactly that node inside the stack. On success it SHALL return 200 with `{"ok": true, "select", "node", "environment", "compiled_sql", "duration_seconds"}`; when dbt reports compile errors it SHALL return 200 with `{"ok": false, "select", "errors", "duration_seconds"}` where `errors` is a list of `{"node", "message"}` entries.

#### Scenario: Successful compile

- **GIVEN** a project node that parses and compiles
- **WHEN** a developer sends `POST /api/develop/compile` with `{"select": "<node>"}`
- **THEN** the response is 200 with `ok: true`, the node's compiled SQL, the environment used, and a duration in seconds

#### Scenario: Node fails to compile

- **WHEN** a compile request targets a node whose compilation fails (e.g. a bad ref)
- **THEN** the response is 200 with `ok: false`
- **AND** `errors` lists at least the failing node name and dbt's error message

#### Scenario: Unknown node

- **WHEN** the selector is a well-formed name that matches no node in the parsed manifest
- **THEN** the response is the 404 error envelope with code `not_found`
- **AND** the selected node is never compiled or executed

### Requirement: Preview executes one node as a bounded read-only query

`POST /api/develop/preview` SHALL accept `{"select": "<node name>", "limit": <int>}` (`limit` optional, default 100, maximum 1000) and execute only a read-only query of that node's compiled SQL against the caller's dev workspace inside the stack.

#### Scenario: Successful preview

- **GIVEN** a node whose upstream relations exist in the caller's dev workspace
- **WHEN** a developer sends `POST /api/develop/preview` with `{"select": "<node>", "limit": 10}`
- **THEN** the response is 200 with `ok: true`, at most 10 row objects, `row_count` equal to the rows returned, and a duration in seconds

#### Scenario: Limit out of bounds

- **WHEN** a preview request carries a limit below 1, above 1000, or non-integer
- **THEN** the response is the 400 error envelope with code `invalid_limit`
- **AND** no dbt execution is attempted

### Requirement: A successful preview reports rows with truncation visible

On success `POST /api/develop/preview` SHALL return 200 with `{"ok": true, "select", "node", "environment", "rows", "row_count", "limit", "truncated", "duration_seconds"}` where `rows` is a list of row objects, `row_count` is the number of rows returned, and `truncated` is true only when a bound cut the sample short.

#### Scenario: Row budget truncates visibly

- **GIVEN** a result set wider than the response byte cap allows
- **WHEN** the preview returns
- **THEN** the response stays within the byte cap, `truncated` is `true`, and `row_count` equals the rows actually returned

### Requirement: Preview reports dbt execution failures as structured errors

When dbt reports execution errors, `POST /api/develop/preview` SHALL return 200 with `{"ok": false, "select", "errors", "duration_seconds"}` where `errors` is a list of `{"node", "message"}` entries. The uniform error envelope SHALL be used only for transport, validation, auth, and timeout failures — never for dbt's own results.

#### Scenario: Runtime query error is structured, not a 500

- **WHEN** the previewed node's query fails at execution time (e.g. a missing relation)
- **THEN** the response is 200 with `ok: false` and `errors` carrying the failing node and message

### Requirement: Freshness refresh reports source freshness read-only

`POST /api/develop/freshness` SHALL accept an optional `{"select": "<source name>"}` and run dbt source freshness inside the stack as a read-only operation, returning 200 with `{"ok": true, "results", "duration_seconds"}` where each `results` entry carries at least `{"source", "status"}` with `status` one of `pass`, `warn`, `error`. dbt-reported failures SHALL return 200 with `ok: false` and structured `errors`.

#### Scenario: Freshness over all sources

- **WHEN** a developer sends `POST /api/develop/freshness` with `{}` against a project with two sources
- **THEN** the response is 200 with `ok: true` and two results entries, each naming its source and a pass/warn/error status

#### Scenario: Freshness for one source

- **WHEN** the request carries `{"select": "<source name>"}`
- **THEN** only that source's freshness is evaluated

### Requirement: Endpoints require a developer-or-higher role resolved fresh per request

Every `/api/develop/*` request SHALL be authenticated as a principal (browser session, machine credential per `add-machine-credentials`, or device-signed proxy identity per `add-dev-proxy`) and authorized with role `developer` or higher, with identity→roles resolved fresh from `add-rbac` on every request. Unauthenticated requests SHALL receive the 401 error envelope; authenticated callers below `developer` SHALL receive the 403 error envelope with code `forbidden`.

#### Scenario: Viewer is denied

- **GIVEN** an authenticated caller whose resolved role is `viewer`
- **WHEN** they send a preview request
- **THEN** the response is the 403 error envelope
- **AND** no dbt execution is attempted

#### Scenario: Unauthenticated request

- **WHEN** a `/api/develop/compile` request arrives with no recognizable credential
- **THEN** the response is the 401 error envelope

#### Scenario: Role change applies without re-login

- **GIVEN** a caller currently holding `developer`
- **WHEN** an admin changes their role and they send the next request with the same credential
- **THEN** the next request is authorized under the newly resolved role

### Requirement: Execution lands in the caller's own dev workspace

The executing identity SHALL be the authenticated principal's own identity, applied through the `OFFTAKE_DEV_USER` seam so dbt resolves to workspace `dev-<user>` (own DuckDB file and schema). A request SHALL NOT be able to select another user's workspace, the shared non-personal environment, or prod, and each successful response SHALL report the `environment` used.

#### Scenario: Response reports the caller's workspace

- **WHEN** user `alice` sends a successful preview request
- **THEN** the response's `environment` is `dev-alice`

#### Scenario: Workspace cannot be chosen by the caller

- **WHEN** a request body contains any field other than the documented ones (including identity, target, environment, or credential fields)
- **THEN** the response is the 400 error envelope with code `invalid_request`
- **AND** no dbt execution is attempted

### Requirement: Only manifest-allowlisted node selection executes

Selectors SHALL be validated as a single exact node name of at most 256 characters with no control characters, SHALL be resolved against the parsed dbt manifest before any execution, and SHALL never accept raw SQL, dbt selection expressions, CLI flags, or command text. Only SQL dbt itself compiles from a manifest node may execute; no user-supplied text may reach a shell or a direct warehouse query.

#### Scenario: SQL text is rejected

- **WHEN** the `select` value is SQL text rather than an exact manifest node name
- **THEN** the response is the 400 error envelope with code `invalid_selector`
- **AND** no dbt execution is attempted

#### Scenario: Selection expression is rejected

- **WHEN** the `select` value is a selection expression such as `tag:daily+` or `state:modified+`
- **THEN** the response is the 400 error envelope with code `invalid_selector`

#### Scenario: Oversized selector is rejected

- **WHEN** the `select` value exceeds 256 characters or the request body exceeds 64 KiB
- **THEN** the response is 400 with code `invalid_selector`, or 413 with code `request_too_large` for the body cap, and no dbt execution is attempted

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

### Requirement: Preview and freshness are read-only, with no build or run semantics

Preview and freshness SHALL execute read-only operations only: no `dbt build`, `dbt run`, or equivalent SHALL be invocable through these endpoints, no warehouse relation SHALL be created, mutated, or dropped, and no run artifacts or snapshots SHALL be persisted for a preview. Compile SHALL write only its own scratch output, never project state or warehouse state.

#### Scenario: Warehouse unchanged by preview

- **GIVEN** a dev workspace's set of relations before a preview
- **WHEN** the preview completes successfully
- **THEN** the workspace's relations and contents are unchanged

#### Scenario: Preview persists no snapshot

- **WHEN** a preview request completes
- **THEN** no new run snapshot or artifact appears under the caller's environment in the artifact store

### Requirement: The server-side execution surface stays bounded

Only `/api/develop/compile`, `/api/develop/preview`, and `/api/develop/freshness` SHALL execute dbt server-side. This is the explicit, narrow amendment to the MVP-SCOPE §4 remote-execution non-goal: bounded remote execution for compile/preview/freshness only — full remote builds, thin-client runs, and any endpoint running arbitrary dbt invocations or commands remain out of scope and nonexistent.

#### Scenario: No remote build endpoint exists

- **WHEN** a request targets any other path purporting to build or run models remotely (e.g. `POST /api/develop/build`)
- **THEN** the response is the 404 error envelope with code `not_found`

#### Scenario: Request bodies cannot smuggle commands

- **WHEN** a `/api/develop/*` body carries fields outside the documented schema
- **THEN** it is rejected with `invalid_request` before any execution

### Requirement: The develop CLI subcommands are thin callers of the API

`offtake develop compile --select <node>` and `offtake develop preview --select <node> [--limit <n>]` SHALL be thin HTTP callers of the corresponding endpoints, resolving the stack endpoint by the documented precedence (`--endpoint` flag, `OFFTAKE_ENDPOINT` env, running local proxy per `add-dev-proxy`) and authenticating with the caller's own identity — never warehouse credentials. They SHALL print the endpoint's JSON response verbatim and perform no local dbt invocation.

#### Scenario: Successful preview through the CLI

- **WHEN** a developer runs `offtake develop preview --select my_model` with a healthy stack
- **THEN** the CLI prints the endpoint's JSON response and exits 0

#### Scenario: Endpoint precedence applies

- **WHEN** both `--endpoint` and `OFFTAKE_ENDPOINT` are set
- **THEN** the flag's value is the endpoint the subcommand calls

### Requirement: The develop CLI follows the 0/1/2 exit contract

The develop subcommands SHALL exit 0 when the response `ok` is true, 1 when `ok` is false (dbt reported errors), and 2 for any error envelope, unreachable endpoint, or missing configuration.

#### Scenario: dbt reports errors

- **WHEN** the endpoint answers `ok: false`
- **THEN** the CLI prints that response and exits 1

#### Scenario: Error envelope relayed

- **WHEN** the endpoint answers with any `4xx`/`5xx` error envelope (including `execution_timeout`)
- **THEN** the CLI relays that envelope and exits 2

#### Scenario: No stack reachable

- **WHEN** no endpoint flag, no `OFFTAKE_ENDPOINT`, and no running proxy exist
- **THEN** the CLI reports the configuration problem on stderr and exits 2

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
