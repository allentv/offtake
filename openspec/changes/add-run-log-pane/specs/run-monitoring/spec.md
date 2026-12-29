# Spec Delta

## ADDED Requirements

### Requirement: Step logs are proxied through the control-plane API

`GET /api/runs/{run_id}/logs/{step}` SHALL return the named step's most
recent log attempt for that run, proxied from the orchestrator's REST API
with server-side credentials that never appear in the response. The 200
body SHALL contain exactly `run_id`, `step`, `content`, `next_offset`, and
`truncated`.

#### Scenario: Response carries no credentials

- **WHEN** the endpoint returns a step's log
- **THEN** the 200 body holds exactly `run_id`, `step`, `content`,
  `next_offset`, and `truncated`, with no orchestrator credentials or
  upstream URLs anywhere in it

### Requirement: Log responses are capped tail windows

Each response SHALL serve the window `[max(offset, end − 512 KiB), end)`
of the step's log: `content` is that window's text, `next_offset` is
`end`, `truncated` is true when bytes before the window were omitted, and
`offset` is a byte offset defaulting to 0.

#### Scenario: Complete log within the cap

- **GIVEN** a finished run whose step log is smaller than 512 KiB
- **WHEN** the endpoint is requested without an offset
- **THEN** the 200 body's `content` is the complete log, `truncated` is
  false, and `next_offset` equals the log's byte length

#### Scenario: Poll returns only appended bytes

- **GIVEN** a client that holds `next_offset` N and a log that has grown by
  less than 512 KiB since N
- **WHEN** it requests `?offset=N`
- **THEN** `content` holds exactly the bytes appended after N and
  `truncated` is false

#### Scenario: Unchanged log yields empty content

- **GIVEN** an offset equal to the log's current end
- **WHEN** the endpoint is requested with that offset
- **THEN** the 200 body's `content` is empty, `next_offset` is unchanged,
  and `truncated` is false

#### Scenario: Oversized log is capped with a marker

- **GIVEN** a step log of 2 MiB
- **WHEN** the endpoint is requested with offset 0
- **THEN** `content` is the log's final 512 KiB, `truncated` is true, and
  `next_offset` equals the log's byte length

### Requirement: Missing runs and steps answer 404

A request for a run that the orchestrator's retained history does not
contain, or for a step that does not belong to that run, SHALL answer with
the standard `404` envelope `{"error": {"code": "not_found", "message":
…}}`. A step that belongs to the run but has produced no output yet SHALL
answer `200` with empty `content` rather than an error, so live polling
never flickers through an error state.

#### Scenario: Unknown run

- **WHEN** the logs endpoint is requested for a run id outside the
  orchestrator's lookup window
- **THEN** the response is `404` with the standard `not_found` envelope

#### Scenario: Step not part of the run

- **WHEN** the logs endpoint names a step that is not one of the run's
  task instances
- **THEN** the response is `404` with the standard `not_found` envelope

#### Scenario: No output yet

- **GIVEN** a run whose step has not written any log output
- **WHEN** that step's log is requested
- **THEN** the response is `200` with empty `content` and `truncated` false

### Requirement: Orchestrator failure surfaces as 502

When the orchestrator's API is unreachable or answers with a server-side
error while serving a log request, the logs endpoint SHALL answer with the
standard `502` envelope `{"error": {"code": "upstream_error", "message":
…}}` — never a partial log body and never a 500.

#### Scenario: Orchestrator unreachable

- **WHEN** the logs endpoint is requested while the orchestrator API cannot
  be reached
- **THEN** the response is `502` with the standard `upstream_error` envelope

#### Scenario: Orchestrator server error

- **WHEN** the logs endpoint is requested and the orchestrator API answers
  with a 5xx status
- **THEN** the response is `502` with the standard `upstream_error` envelope

### Requirement: The logs endpoint accepts GET only

Any method other than `GET` on `/api/runs/{run_id}/logs/{step}` SHALL
answer `405` with the standard `method_not_allowed` envelope.

#### Scenario: POST is rejected

- **WHEN** `POST /api/runs/{run_id}/logs/{step}` is requested
- **THEN** the response is `405` with the standard `method_not_allowed`
  envelope

### Requirement: Step-log access requires the viewer role

The logs endpoint SHALL be gated by the shared authorization gate: a caller
whose freshly resolved roles include `viewer` (human session or machine
identity) receives the normal response; a caller without it SHALL be denied
under that gate's contract, and the denial response MUST NOT contain log
content.

#### Scenario: Viewer reads a log

- **GIVEN** a caller holding the viewer, developer, or admin role
- **WHEN** it requests a run's step log
- **THEN** the normal log response is returned

#### Scenario: Caller without viewer is denied

- **GIVEN** a caller whose resolved roles do not include viewer
- **WHEN** it requests a run's step log
- **THEN** the request is denied by the shared authorization gate and the
  response carries no log content

### Requirement: Run detail refreshes step logs while a run is live

The run detail screen SHALL load the selected step's log from
`GET /api/runs/{run_id}/logs/{step}`, passing its `next_offset` back as
`offset` on each refresh, and SHALL refresh on the shared run poll cadence
(10 s) only while the run is non-terminal — terminal runs load once and stop
requesting. Every step in the run's step list SHALL be selectable for its
log. Output written while the screen is open SHALL appear within one refresh
interval without user action.

#### Scenario: Any step's log is selectable

- **GIVEN** a run detail screen listing the run's steps
- **WHEN** the user activates a step row
- **THEN** the log pane loads that step's log from the logs endpoint

#### Scenario: Live output appears within one refresh

- **GIVEN** a running run whose selected step is still writing output
- **WHEN** one refresh interval elapses
- **THEN** the lines appended since the previous poll render without user
  action

#### Scenario: Terminal run stops polling

- **GIVEN** a run that has reached a terminal state
- **WHEN** the log pane has rendered its first load
- **THEN** no further log requests are issued while the screen stays open

#### Scenario: Empty log is an empty state

- **GIVEN** a selected step with no output yet (empty `content`)
- **WHEN** the pane renders
- **THEN** the pane shows an empty state, not an error notice

### Requirement: Truncated logs show an omission marker

When a log response carries `truncated` true, the log pane SHALL render a
visible marker that earlier lines were omitted, alongside the served text;
responses without truncation SHALL render without the marker.

#### Scenario: Omission is disclosed

- **GIVEN** a log response with `truncated` true
- **WHEN** the pane renders it
- **THEN** a marker states that earlier lines were omitted and the served
  text is shown in full

#### Scenario: Normal growth has no marker

- **GIVEN** successive polls whose responses all carry `truncated` false
- **WHEN** the pane appends them
- **THEN** the accumulated log renders with no omission marker

### Requirement: Run detail demotes the scheduler UI to an advanced link

The run detail screen SHALL offer exactly one link that leaves the control
plane — an advanced link to the orchestrator's own UI for that run, labeled
as the scheduler/advanced view, opening the run in the orchestrator's
interface via external navigation. All diagnostic actions (steps, node
results, full step logs, artifact downloads, blast radius, rerun) SHALL
remain reachable inside the control plane without following that link.

#### Scenario: Advanced link opens the run in the scheduler UI

- **GIVEN** a run detail screen
- **WHEN** the user activates the advanced/scheduler link
- **THEN** the orchestrator's own view of that run opens via external
  navigation while the control-plane tab keeps its run detail route

#### Scenario: Diagnostics stay in the control plane

- **GIVEN** a failed run's detail screen
- **WHEN** the user reads step logs, node results, downloads artifacts, and
  opens the blast radius
- **THEN** each action completes inside the control plane without following
  the scheduler link

### Requirement: Run results endpoint behavior is unchanged

`GET /api/runs/{run_id}/results` SHALL keep its existing contract: `200`
with `{run_id, results, logs}` where `results` and `logs` are `null` until
a run snapshot exists, and afterwards `results` is the node-results list (or
`null` when unreadable) with `logs` the per-step latest-attempt map (or
`null` when the snapshot captured none). The new logs endpoint adds a live
source and MUST NOT alter this response's fields, values, or null semantics.

#### Scenario: Before a snapshot exists

- **WHEN** results are requested for a run with no snapshot yet
- **THEN** the response is `200` with `results` null and `logs` null

#### Scenario: After a snapshot is captured

- **WHEN** results are requested for a run whose snapshot holds
  `run_results.json` and step logs
- **THEN** the response is `200` with the node-results list in `results`
  and the per-step log map in `logs`, in the pre-existing shape