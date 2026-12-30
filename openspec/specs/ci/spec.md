# ci Specification

## Purpose

Make Offtake's CI contract work from any runner topology: one CLI and one
exit-code/selection contract executed either on the invoking runner or
delegated into the stack, chosen by reachability rather than CI vendor
identity, with a stable machine-readable report for PR comments and
external integrations.

## Requirements

### Requirement: CI execution mode is selectable and defaults to auto

`offtake ci run` and `offtake ci build` SHALL accept `--execution` with
values `local`, `delegated`, and `auto`; when the flag is omitted the mode
SHALL be `auto`. The mode SHALL NOT change the meaning of any other
argument.

#### Scenario: Flag omitted means auto

- **GIVEN** no `--execution` flag and no prior mode selection
- **WHEN** `offtake ci run --pr 42` is invoked
- **THEN** the run proceeds under the `auto` decision rule
- AND all other flags behave exactly as in `local` mode

#### Scenario: Explicit local never contacts the stack

- **WHEN** `offtake ci build --execution local` runs with the stack down
- **THEN** the local build executes exactly as today and no stack
  reachability probe is attempted

### Requirement: Local execution keeps the current contract

In `local` mode dbt SHALL execute on the invoking runner with the CLI
setting `OFFTAKE_CI_SCHEMA` to `offtake_ci_<pr>` as it does today, and the
existing exit codes (0 pass, 1 dbt lint/test/build failure, 2 configuration
or parse error) and selection behavior SHALL be unchanged.

#### Scenario: Local CI run behaves as before this change

- **WHEN** a local-mode PR run builds with a prod manifest present
- **THEN** dbt runs with `--select state:modified+ --defer --state <prod>`
  into `offtake_ci_<pr>`
- AND its exit code matches what the same inputs produced before
  `--execution` existed

### Requirement: auto decides by stack reachability, never by vendor identity

The `auto` rule SHALL be decided solely by a bounded reachability probe of
the stack (`GET /api/ci/topology`, default timeout 2 s, single attempt):
`delegated` iff the probe returns HTTP 200 with `runner_available: true`
and `warehouse_reachable: true`, otherwise `local` with one stderr line
naming the deciding condition. CI-vendor identity SHALL never influence
the decision.

#### Scenario: Ready stack selects delegated

- **GIVEN** the probe returns 200 with both `runner_available` and
  `warehouse_reachable` true
- **WHEN** `offtake ci run --pr 42` runs without `--execution`
- **THEN** the run is executed through the stack
- AND stderr records that readiness chose delegated

#### Scenario: Unreachable or unready stack falls back to local

- **GIVEN** the probe times out, or returns a non-200, or reports the
  runner unavailable or the warehouse unreachable
- **WHEN** `offtake ci run --pr 42` runs without `--execution`
- **THEN** the run executes locally as today
- AND stderr names which condition decided local

#### Scenario: Same topology, different CI vendors, same decision

- **GIVEN** one stack state and one workspace
- **WHEN** the command runs under two different CI systems' environments
- **THEN** both invocations select the same execution mode

### Requirement: Creating a CI run is a versioned JSON contract

`POST /api/ci/runs` SHALL accept a versioned JSON request (`v: 1`) with
the PR number, command (`run` or `build`), run options (`select`,
`full_refresh`, `skip_lint`), and the project source as a base64-encoded
gzipped tar under a size bound, answering 201 with `{v, run_id, pr,
schema, status}` where `schema` is the server-computed `offtake_ci_<pr>`
and `status` is `queued`. Failures SHALL use the uniform
`{"error":{"code","message"}}` envelope and create no run.

#### Scenario: Create succeeds

- **WHEN** a well-formed create request with source is posted
- **THEN** the response is 201 carrying the run id, `queued` status, and
  `offtake_ci_<pr>` as the schema the stack will use
- AND the request is authenticated per the machine-identity capability
  (dependency note only; this capability defines no token mechanics)

#### Scenario: Unsupported envelope version rejected

- **WHEN** a create request carries a `v` other than 1
- **THEN** it fails with the uniform error envelope and no run is created

#### Scenario: Invalid payload rejected

- **WHEN** a create request has a missing or non-positive `pr`, a command
  outside `run`/`build`, malformed source data, or a body over the size
  bound
- **THEN** it fails with the uniform error envelope and no run is created

### Requirement: Delegated execution runs the same steps with server-set configuration

In `delegated` mode the stack SHALL execute in its runner container the
same steps as local mode: lint unless skipped, deps and parse, then the
state build with `state:modified+ --defer --state <prod>` (or the explicit
`--select`, degrading to a full build with a warning when no prod manifest
exists). `OFFTAKE_CI_SCHEMA` SHALL be set by the server to
`offtake_ci_<pr>`, profiles SHALL resolve from server-held configuration,
and the request SHALL carry no warehouse credentials.

#### Scenario: Selection parity across modes

- **GIVEN** a prod manifest exists on the stack
- **WHEN** the same PR sources run once with `--execution local` and once
  with `--execution delegated`
- **THEN** both builds select `state:modified+` with `--defer --state`
  against the same prod manifest
- AND both build into the schema `offtake_ci_<pr>`

#### Scenario: Server-held profiles, no client credentials

- **WHEN** a delegated run is created
- **THEN** the request contains source and run options only
- AND warehouse credentials come from the stack's own configuration

### Requirement: Delegated runs use a fresh, disposable workspace

Each delegated run SHALL execute in a fresh workspace, and the uploaded
source SHALL be deleted after the run finishes; no compiled or cached
output SHALL survive into a later run.

#### Scenario: Fresh workspace per run

- **WHEN** two delegated runs execute sequentially from different checkouts
- **THEN** the second run starts from its own uploaded source with no
  compiled or cached output from the first

### Requirement: Delegated run status is pollable and results land as run snapshots

`GET /api/ci/runs/{run_id}` SHALL return a versioned payload with
`status` in {`queued`, `running`, `passed`, `failed`, `error`}, `exit_code`
(null until terminal, then 0/1/2 for passed/failed/error), `pr`, `schema`,
and queued/started/finished timestamps; unknown ids SHALL return 404 with
the uniform envelope. Finished runs SHALL be readable through the existing
run-snapshot endpoints.

#### Scenario: Status progresses to a terminal state

- **WHEN** a queued run is claimed, executed, and completes with a dbt
  failure
- **THEN** successive polls report `running` and then `failed` with
  `exit_code` 1 and the finish timestamp set

#### Scenario: Unknown run id rejected

- **WHEN** status is polled for an id that was never created
- **THEN** the response is 404 with the uniform error envelope

#### Scenario: Results served by existing endpoints

- **WHEN** a delegated run has finished
- **THEN** `GET /api/runs/{run_id}/results`, the run-artifact downloads,
  and `GET /api/runs/{run_id}/blast-radius` serve that run's
  `run_results.json`, `manifest.json`, and persisted `selection.json`

#### Scenario: CLI persists the delegated run record for wrappers

- **WHEN** `offtake ci run` or `offtake ci build` completes in delegated
  mode
- **THEN** the CLI writes `target/ci-run.json` carrying `v`, `run_id`,
  `pr`, `command`, `status`, and `exit_code`
- AND the file is not written in local mode

### Requirement: Exit codes are identical across execution modes

`offtake ci run|build` SHALL exit 0 on pass, 1 on dbt lint/test/build
failure, and 2 on configuration, parse, or transport failure in every mode.
Explicit `delegated` against an unreachable or unready stack SHALL exit 2
with the failure printed; polling SHALL tolerate bounded transient
failures before exiting 2; no mode SHALL introduce a new exit code.

#### Scenario: Same dbt outcome, same exit code in both modes

- **GIVEN** a build whose dbt test fails
- **WHEN** the run executes locally and, separately, through the stack
- **THEN** each invocation exits 1

#### Scenario: Explicit delegated with the stack down

- **WHEN** `offtake ci run --execution delegated` runs while the stack is
  unreachable
- **THEN** the command exits 2 and prints the transport failure
- AND no silent fallback to local execution occurs

#### Scenario: Polling survives blips, fails after bound

- **GIVEN** the stack returns transient errors while a delegated run is in
  flight
- **WHEN** a poll fails once and later succeeds
- **THEN** the run continues normally
- AND if polling keeps failing past the retry bound the command exits 2

### Requirement: The CI API is vendor-invisible

The CI execution API SHALL be vendor-neutral: no request field SHALL
identify a CI system, no server behavior SHALL vary with which CI system
called it, and unknown request fields SHALL be ignored rather than routed
on. The system SHALL NOT provide a server-side CI adapter registry, a
registration step, a plugin API, or any per-vendor configuration surface;
adapter selection happens entirely in the caller's pipeline YAML.

#### Scenario: Identical requests, identical behavior

- **GIVEN** two requests with identical bodies
- **WHEN** they arrive from different CI systems (differing only in
  ignored unknown fields or headers)
- **THEN** both create equivalent runs with identical responses and
  execution behavior

#### Scenario: No vendor config exists server-side

- **WHEN** an operator configures the stack for CI delegation
- **THEN** the configuration contains only stack-side settings (runner,
  warehouse, artifacts, credentials) with no per-vendor entry of any kind

### Requirement: CI state and artifacts have an API transport beside the store

`offtake artifacts push`, `offtake artifacts seed-state`, and the prod
state fetch inside `offtake ci run|build` SHALL support `--via api` beside
the default store transport, both resolving the same D7 layout
`<root>/<project>/<env>/`. Via the API, `GET`/`POST
/api/artifacts/{project}/{env}/{name}` serve manifest, run results, and
catalog JSON with the uniform error envelope. Store-transport behavior
 SHALL remain unchanged.

#### Scenario: Push via API lands in the same layout

- **WHEN** `offtake artifacts push --via api` uploads a project's
  `manifest.json` for env `prod`
- **THEN** the artifact is persisted at `<root>/<project>/prod/`
  identically to the store transport
- AND a manifest whose `metadata.project_name` does not match the project
  is rejected with the envelope and nothing written (CLI exits 2)

#### Scenario: State fetch degrades like a missing manifest

- **GIVEN** `--via api` and a stack that answers 404 for the prod manifest
- **WHEN** `offtake ci build` resolves state
- **THEN** the build runs without `--defer --state` with a warning
  (existing full-build degradation)

#### Scenario: State fetch outage is a hard error

- **GIVEN** `--via api` and the API unreachable or erroring
- **WHEN** `offtake ci build` resolves state
- **THEN** the command exits 2 without running dbt

#### Scenario: seed-state via API keeps the overwrite rule

- **WHEN** `offtake artifacts seed-state --via api` targets an env that
  already has a manifest without `--force`
- **THEN** the command exits 2 and the existing manifest is untouched
- AND with `--force` the manifest is replaced and the written location is
  reported

### Requirement: The CI report JSON is a versioned schema contract

`offtake ci report --format json` SHALL emit a versioned JSON document
conforming to the committed schema `schemas/ci-report.schema.json`,
derived from a single origin's `run_results.json` and `selection.json`:
verdict, node results and counts, selection (null when unrecorded),
project, PR (null when not a PR run), and generation time. Schema changes
SHALL be additive within a version; breaking changes SHALL bump the
version.

#### Scenario: JSON conforms to the committed schema

- **WHEN** the command runs over a directory holding valid
  `run_results.json` and `selection.json` with `--format json`
- **THEN** stdout is a JSON document that validates against
  `schemas/ci-report.schema.json`

### Requirement: Report markdown is a rendering with a fixed exit contract

`--format markdown` SHALL render the same report data without adding
information, and `offtake ci report` SHALL exit 0 whenever the report is
produced — whatever the run's verdict — and 2 when its inputs are missing
or unparseable.

#### Scenario: Markdown is a pure rendering

- **WHEN** the same inputs are rendered with `--format markdown`
- **THEN** the verdict, counts, failing nodes, and selection rows match
  the JSON document exactly
- AND no figure appears in markdown that is absent from the JSON

#### Scenario: Failed run still reports successfully

- **GIVEN** a run whose `run_results.json` contains failed nodes
- **WHEN** the report is generated
- **THEN** the verdict is fail and the command exits 0

#### Scenario: Missing selection degrades, missing results fail

- **WHEN** the report runs with `run_results.json` present but no
  `selection.json`
- **THEN** `selection` is null and the command exits 0
- **WHEN** the report runs without `run_results.json`
- **THEN** the command exits 2 with the missing input named

### Requirement: A conforming wrapper satisfies the six-point checklist

A CI wrapper SHALL conform to the Offtake CI contract when it: (a) maps
the pipeline's PR identity to `--pr <n>`; (b) propagates the CLI's exit
codes 0/1/2 unchanged as the pipeline's result; (c) wires PR-close
cleanup to `offtake ci cleanup` or `POST /api/events`; (d) delegates
cancellation to the CI-native mechanism, since Offtake defines none; (e)
supplies `OFFTAKE_TOKEN` and the stack endpoint from the CI's secret
store; and (f) passes `--execution` explicitly or leaves the `auto`
default.

#### Scenario: Exit codes gate the pipeline

- **WHEN** `offtake ci run` exits 1 inside a conforming wrapper
- **THEN** the pipeline step fails with exit code 1 and the PR check
  reports failure
- AND an exit 2 surfaces as a distinct configuration error, not a test
  failure

#### Scenario: PR close triggers cleanup

- **WHEN** the pipeline's PR-closed event fires
- **THEN** the wrapper invokes `offtake ci cleanup` locally or delivers
  `pr.closed` to `POST /api/events`, per its wiring choice

#### Scenario: Cancellation stays CI-native

- **WHEN** a developer cancels a superseded pipeline run
- **THEN** the wrapper performs no cancellation request against Offtake

### Requirement: Reference wrappers are copyable templates over the CLI

The reference bundle SHALL be user-consumable templates to copy, not
dependencies to import: a GitHub Actions composite wrapper under
`pipelines/` as the primary reference and a sketched Buildkite example,
both documented in `docs/ci.md` together with the capability expectation
for self-hosted runners — a runner needs either warehouse and artifact
access with dbt available (`local`), or only network reach to the stack
endpoint plus `OFFTAKE_TOKEN` (`delegated`).

#### Scenario: Copied composite template runs and comments

- **WHEN** a user copies the composite template into their repository,
  fills the PR, execution, and endpoint inputs, and runs it on a PR
- **THEN** it invokes `offtake ci run` with those inputs, gates on its
  exit code, and posts the markdown report to the PR
- AND no server-side registration or per-vendor configuration is required

#### Scenario: Delegated from a bare runner

- **GIVEN** a self-hosted runner with no dbt and no warehouse credentials
  but network reach to the stack endpoint and a valid `OFFTAKE_TOKEN`
- **WHEN** the wrapper runs with `--execution delegated`
- **THEN** the CI run completes and its exit code and report are produced
  through the stack