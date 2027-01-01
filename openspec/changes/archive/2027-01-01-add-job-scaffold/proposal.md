# Proposal

## Why

A valid `offtake.jobs.yml` today can only be produced by reading
`docs/job-spec.md` and hand-editing YAML until validation stops failing —
the control-plane UI can list and run jobs but gives no help authoring one.
The ratified "jobs stay code" direction wants the UI to scaffold and
validate job YAML for a copy-into-repo → PR flow, never to edit it.

## What Changes

- New `POST /api/jobs/validate` endpoint: accepts `{"yaml": "…"}`, runs the
  same `parse_job_spec` used at deploy time; success returns a structured
  summary of the parsed spec, failure returns the standard error envelope
  with field-level detail (and line/column for YAML syntax errors).
- New `GET /api/jobs/templates[?preset=nightly|manual|apply]` endpoint:
  returns YAML snippets that conform to job-spec `version: 1`, derived from
  the fields and defaults in `jobspec.py`, for a UI "New job" flow.
- `JobSpecError` gains structured error context — the offending field path,
  and line/column for YAML syntax errors — while human-readable messages,
  fail-fast strictness, and the CLI exit-code contract (0/1/2) stay
  unchanged.
- New `/jobs/new` screen: preset picker + form → live validation through the
  validate endpoint → complete YAML displayed for copy. Explicitly out of
  scope: server-side file writes, any editing of existing jobs, and any
  scheduling UI — jobs remain git-reviewed code.

## Capabilities

### New Capabilities

- none — both endpoints and the screen extend the existing job-spec /
  scheduling contract.

### Modified Capabilities

- `orchestration`: job-spec validation becomes reachable pre-commit through
  a JSON API that reports field-level error context; version-1 job templates
  are served for scaffolding; a control-plane screen scaffolds and validates
  a new job spec end to end while jobs stay git-reviewed (no server-side
  writes, no job editing).

## Impact

- `src/offtake/jobspec.py` — `JobSpecError` carries structured field (and,
  for YAML syntax errors, line/column) context; validation rules and exit
  behavior unchanged.
- `src/offtake/webapi.py` — two new routes; the HTTP handler must read
  request bodies (it currently ignores them) and `route_request` gains a
  body parameter.
- `web/src` — API client gains POST-with-body support; a new screen joins
  the existing Orchestration → Jobs route hierarchy (no left-nav change);
  Jobs list gains a "New job" entry point.
- `docs/ui.md`, `docs/job-spec.md` — document the new screen, endpoints, and
  error-context detail.
- No Airflow/adapter changes, no job-spec schema change (`version` stays 1),
  no app-shell navigation change; no overlap with in-flight changes
  (`add-settings-nav`, `add-environment-settings`, `add-login`, etc.).