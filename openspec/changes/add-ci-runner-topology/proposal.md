# Proposal

## Why

Offtake's CI contract (`offtake ci run|build`) only works from a runner
topology that can itself reach the warehouse and the artifact store: the CLI
is a pure local executor. A hosted CI runner (no warehouse credentials, no
object-store access) or one sitting outside the operator's network cannot run
the contract at all, so dbt Cloud parity silently depends on where the CI
runner happens to sit. Making the same contract work from any runner topology
— execute locally as today, or delegate execution into the stack the operator
already runs — is what "self-hosted dbt Cloud" requires.

## What Changes

- `offtake ci run|build --execution local|delegated|auto` (default `auto`):
  `local` is today's behavior, unchanged; `delegated` POSTs a create request
  to ui-api, the stack's runner container executes with the **server-set**
  `OFFTAKE_CI_SCHEMA` and server-held profile configuration, and the CLI polls
  status back. Both modes map to identical exit codes (0/1/2) and identical
  selection semantics (`state:modified+ --defer --state <prod>`). `auto`
  decides from a documented reachability/warehouse probe of the stack — never
  from CI-vendor identity.
- New CI-run endpoints on the control-plane JSON API: create (versioned JSON
  envelope carrying the PR identity, options, and the project source archive)
  and get-status, using the uniform error envelope; run results land as run
  snapshots under the existing `runs/<scope>/<run_id>/` layout, so the
  existing results/artifacts/blast-radius readers serve them unchanged.
- Artifact transport with two sanctioned paths and one D7 layout: direct
  `s3://` via boto3/`AWS_ENDPOINT_URL` (exists, unchanged) **or** API
  passthrough — `GET`/`POST /api/artifacts/{project}/{env}/{name}` for
  fetching CI state, publishing run artifacts, and seeding prod state over
  the API, selected by `--via api` on the existing artifact/CI commands.
- `offtake ci report --format json|markdown` over `run_results.json` +
  `selection.json`: a stable, versioned JSON document conforming to a
  committed JSON Schema (intended repo location: `schemas/ci-report.schema.json`
  in a new shared `schemas/` area at the repo root, alongside the schema
  `add-ci-event-ingress` introduces); markdown is a rendering of the same
  data. This report contract is the sanctioned deep-integration surface for
  PR comments and any external tooling (Jenkins plugins etc.) — those
  integrations live entirely outside the stack.
- Reference bundle, documented in `docs/ci.md`: a GitHub Actions composite
  wrapper as a **user-copied template** (thin, over the CLI; lives under
  `pipelines/`), a sketched Buildkite example, a conforming-wrapper
  checklist, and the capability expectation for self-hosted runners. The
  stack has no notion of which CI system called it — adapter selection
  happens entirely in the user's pipeline YAML.
- Explicit anti-goal recorded: no server-side CI adapter registry, no
  registration step, no per-vendor config surface on the API.

**Out of scope:** event ingress and cleanup automation
(`add-ci-event-ingress` — `POST /api/events` is only referenced by the
wrapper checklist); machine credential issuance, tokens, and scopes
(`add-machine-credentials` — noted as the auth dependency for the new
routes); job editing; control-plane UI work.

## Capabilities

### New Capabilities

- `ci` — CI runner topology: execution-mode selection and the `auto`
  decision rule, the delegated create/status endpoint contract, exit-code
  and selection parity across modes, vendor invisibility at the API, API
  artifact transport for CI state, the CI report contract, and wrapper
  conformance.

### Modified Capabilities

(none — `state-management`'s CI-state rules, `run-monitoring`,
`orchestration`, and `prod-apply` behavior are unchanged; API transport and
the delegated path are additive, and local mode keeps its current contract
verbatim.)

## Impact

- `src/offtake/cli.py`: `--execution` and `--via` flags on `ci run|build`,
  source-archive packing, a small HTTP client for the API transport, the
  `ci report` command, and a worker loop subcommand for the runner service.
- `src/offtake/webapi.py`: `/api/ci/*` and `/api/artifacts/*` routes,
  POST-body plumbing for `route_request` (the same structural change
  `add-ci-event-ingress` makes — coordinate so conventions don't diverge),
  run-status reading from the snapshot store.
- `src/offtake/snapshot.py` / run artifacts: `selection.json` joins the
  run-artifact download allowlist (`GET /api/runs/{id}/artifacts/{name}`).
- `docker-compose.yml`: the `runner` service gains a worker default command
  (still profile-gated, so default stacks stay local-mode); `ui-api` needs a
  writable artifacts mount and run-staging env (compose edits shared with
  `add-ci-event-ingress`).
- New committed JSON Schemas in a shared `schemas/` area:
  `schemas/ci-report.schema.json` plus the CI-run create/status
  request/response schemas.
- Docs and pipelines: `docs/ci.md` (execution modes, decision rule,
  wrapper checklist, self-hosted expectations, reference templates),
  `docs/ui.md` (new endpoints), `pipelines/` wrapper templates,
  `pipelines/reference-ci.sh` parity note.
- Dependencies noted, not defined here: `add-machine-credentials`
  (`Authorization: Bearer` `OFFTAKE_TOKEN`; its scope registry already
  anticipates `ci:run`, `artifacts:read`, `artifacts:write` for exactly
  these routes) and `add-ci-event-ingress` (`POST /api/events` for the
  cleanup wiring item in the wrapper checklist).