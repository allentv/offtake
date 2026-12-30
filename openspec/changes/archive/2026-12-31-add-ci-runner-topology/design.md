# Design

## Context

- `offtake ci run|build` is a pure local executor today (`cli.py`): it sets
  `OFFTAKE_CI_SCHEMA=offtake_ci_<pr>`, runs lint → deps/parse → state
  build, and exits 0/1/2. State comes from the D7 artifact layout, local or
  `s3://` via boto3 (`artifacts.py`).
- `ui-api` (`webapi.py`) is a socket-light JSON router: `route_request`
  returns `(status, payload)` with no request-body parameter yet, errors
  always use the `{"error":{"code","message"}}` envelope, and run results
  are served from run snapshots at `<mount>/runs/<dag_id>/<run_id>/`
  located by run id alone (`snapshot.py` — `find_run_snapshot` matches any
  dag segment, `snapshot_run` copies `target/{manifest,run_results,
  selection}.json` plus step logs there).
- The compose stack has a profile-gated `runner` service (runner image =
  dbt-oss + offtake; "dbt execution for CI and manual runs — the CI
  entrypoint") and `ui-api` reading the artifacts mount read-only.
- In-flight changes own adjacent seams: `add-machine-credentials` (Bearer
  `OFFTAKE_TOKEN`, scope registry already naming `ci:run`,
  `artifacts:read`, `artifacts:write`), `add-ci-event-ingress`
  (`POST /api/events`, HMAC, POST-body plumbing in `route_request`,
  writable ui-api mounts), `add-k8s-deployment` (packaging).
- See proposal.md for motivation; specs/ci/spec.md for the behavioral
  contract this design implements.

## Goals / Non-Goals

**Goals:**

- One CI contract, two execution locations, provably identical exit codes
  and selection semantics.
- An execution dispatch that keeps ui-api free of docker and dbt, keeps
  credentials server-side, and ports to k8s without redesign.
- JSON-only external wire (committed schemas), one D7 layout regardless of
  transport, report usable by pipelines and third-party tooling.

**Non-Goals:**

- Event ingress, webhook automation, cleanup automation
  (`add-ci-event-ingress`); tokens, scopes, issuance
  (`add-machine-credentials`); UI screens; job editing; job-spec changes;
  offline/air-gap behavior; server-side cancellation or retry of CI runs.

## Decisions

### D1. Delegated dispatch: a pull-based worker inside the runner container

The stack executes delegated runs through a worker loop — `offtake ci
worker`, the default command of the compose `runner` service (still behind
`profiles: ["runner"]`, so default stacks keep `auto → local`). The worker
polls the shared artifacts mount for queued runs, claims them atomically,
runs the existing `ci run`/`ci build` code path in a fresh workspace, and
writes status and snapshots back — entirely through the filesystem ui-api
already serves. No worker-to-API HTTP, no new auth surface.

Alternatives considered:

- **ui-api spawns `docker compose run runner …`** (docker socket in the
  API container): rejected — a host-root-equivalent socket in the
  internet-facing API container is the wrong trust posture next to RBAC
  and machine credentials, and it does not port to k8s.
- **dbt in-process in ui-api**: rejected — blocks the request-serving
  process on builds, duplicates the executor, and would need project
  mounts flipped read-write for every consumer.
- **Airflow DAG per CI run**: rejected — architecture.md is explicit that
  DAG tasks run in `airflow`, not the runner; CI runs are not jobs in
  `offtake.jobs.yml` (jobs stay code), and they would pollute job history.

Filesystem claim protocol: ui-api writes
`<mount>/runs/ci/<run_id>/{run.json, source.tar.gz}` at create; the worker
claims by creating `run.lock` with `O_CREAT|O_EXCL` (single winner), sets
`OFFTAKE_CI_SCHEMA=offtake_ci_<pr>` in its own process env, unpacks the
source under `OFFTAKE_CI_WORKSPACE_ROOT/<run_id>` (container-local,
ephemeral), executes, then replaces `run.json` atomically (tmp +
`os.replace`) through `queued → running → passed|failed|error` with
`exit_code` 0/1/2, stages phase logs (lint/prepare/build) under the
snapshot's `logs/task_id=…` layout, and calls the existing
`snapshot_run(dag_id="ci", …)` writer. The source archive and workspace
are deleted after completion.

Worker liveness/warehouse probe: every ~10 s the worker refreshes
`<mount>/_ci/worker.json` (`worker_id`, `heartbeat_at`, `warehouse_reachable`
from a bounded `dbt debug` against the stack's profiles, re-probed at most
every 60 s). ui-api's topology endpoint reads it: `runner_available` =
heartbeat fresher than 3× the interval.

### D2. Run records live in the run-snapshot directory

One directory per run under `runs/ci/<run_id>/` holds the status record
(`run.json`), the staged source (deleted after unpack), and the final
snapshot files. Rationale: `find_run_snapshot` already locates snapshots by
run id across any dag segment, so `GET /api/runs/{id}/results`,
`…/artifacts/{name}`, and `…/blast-radius` serve CI runs with zero
changes to their readers; status is a plain file read by ui-api. Run ids
are `ci_<24 hex>` (path-segment safe, no collision with Airflow run ids).
Airflow-backed listing (`GET /api/runs`, run detail) intentionally does
not include CI runs — their surface is `/api/ci/runs/{id}`.

### D3. Source transfer: single versioned JSON create, archive inside the body

`POST /api/ci/runs` carries `{"v":1, "pr", "command", "select"?,
"full_refresh"?, "skip_lint"?, "source":{"data": <b64 gzip tar>,
"sha256"?}}`. Rationale: the encoding policy pins external wire as JSON +
committed schemas; both ends are ours so a self-describing `v` field is
enough versioning; and uploading the checkout means the stack needs **no
git credentials** — keeping `add-machine-credentials` scoped to API auth
and keeping git/webhook concerns with `add-ci-event-ingress`.

Alternatives: stack clones from git coordinates (server-side repo
credentials, overlaps event ingress) — rejected; multipart upload (binary
wire, harder envelope parity) — rejected; two-step create → PUT source →
start (three round-trips for a payload that is KBs–MBs) — rejected.

Exclusions applied by the CLI when packing: `.git`, `target`, `logs`,
`dbt_packages`, `dbt_modules`, `__pycache__`, `.venv`, `*.duckdb` — `dbt
deps` re-runs server-side, compiled output must not leak between origins.
Server-enforced decoded size bound (default 50 MiB) → 413 with the
uniform envelope.

### D4. Profiles and warehouse credentials stay server-side

The worker always passes `--profiles-dir` pointing at the stack's profile
configuration (compose env `OFFTAKE_PROFILES_DIR`, defaulting to the
mounted sample project's dir), so the uploaded project's `profiles.yml` is
never what authenticates to the warehouse. This is the dbt Cloud model —
profiles are environment-level, held by the platform — and it is why
delegated runs need zero credentials in the request.

### D5. The auto rule is one bounded probe, stack-first

As specified in specs/ci/spec.md: `delegated` iff `GET /api/ci/topology`
answers 200 within 2 s with `runner_available && warehouse_reachable`,
else `local` with a stderr line naming the deciding condition.

Rationale: when the stack is ready it holds canonical prod state and the
warehouse credentials, so delegated execution is exactly Cloud parity; a
stack that is down or unready drops every invocation onto today's local
path, so CI never starts depending on stack uptime. Deliberately **no
local `dbt debug` probe** — it would add seconds to every CI run and a
second failure class; and because the worker only exists when the operator
enables the `runner` profile, existing deployments see `auto → local`
with no behavior change. Vendor identity never enters the rule (specs:
vendor invisibility).

### D6. API artifact transport reuses one write endpoint; seed's overwrite rule is checked client-side

- `GET /api/artifacts/{project}/{env}/{name}` serves the JSON artifact;
  404 envelope when absent.
- `POST /api/artifacts/{project}/{env}/{name}` persists it under D7,
  validating `manifest.json` as an object whose `metadata.project_name`
  matches the project (foreign → envelope, CLI exits 2).
- `seed-state --via api` implements the never-silently-replace rule by
  GET-ing first (exists && !force → exit 2, nothing written) before
  POST-ing; this mirrors the local seed's check-then-write and avoids a
  second, differently-behaving write endpoint or `mode` query parameters.
- State fetch in `ci run|build --via api` downloads the prod manifest to
  a temp dir — 404 degrades to a full build (parity with a missing
  manifest), any other failure exits 2 (parity with an s3 outage).

The CLI gets one flag, `--via store|api` (default `store`), on
`artifacts push`, `artifacts seed-state`, `ci run`, and `ci build`. No
env-var switch — the flag is explicit in pipeline YAML where it is
reviewable.

### D7. Report: data model first, schema committed, markdown as renderer

One function loads (run_results, selection) from a single origin —
`--run <id>` fetches both via the run-artifact endpoints (adding
`selection.json` to `ALLOWED_ARTIFACTS`), else `--from <dir>` (default
`target/`) — and produces one report dict; JSON serializes it, markdown
renders it. The committed `schemas/ci-report.schema.json` (repo-root `schemas/`
area, shared with the event-ingress schema) is validated against
golden-output tests. Verdict:
`fail` iff any result status is `fail`/`error`, else `pass`. For the
wrapper chain after a delegated run, `ci run|build` writes
`target/ci-run.json` so the template can pass `--run $(jq -r .run_id …)`.

Rejected: a server-side report endpoint — the report must work for local
runs too, and the integration surface the founder sanctioned is the
schema, not an endpoint.

### D8. Templates, not dependencies

The GitHub Actions reference is a composite action file users **copy**
into their repo (`pipelines/github-actions/offtake-ci/action.yml`,
documented for copying into `.github/actions/offtake-ci/`): install/use
the CLI, `offtake ci run --execution …`, read `target/ci-run.json`,
`offtake ci report --format json|markdown`, post the PR comment. The
Buildkite example is a sketched `pipeline.yml` in docs/ci.md. Nothing is
published for import; there is no registration step. **Anti-goal** (also
in specs): a server-side adapter registry or per-vendor config surface
must never exist — it would reintroduce the vendor coupling the job-spec
model removed.

### D9. Seam coordination

- POST-body plumbing: `route_request` gains a `body: bytes | None`
  parameter in both this change and `add-ci-event-ingress`; implement to
  the same shape (body passed once, decoded by the route) and reconcile
  at integration.
- Compose `ui-api` mounts go read → write for the artifacts mount
  (run creation, status writes) — the same edit
  `add-ci-event-ingress` needs for events/cleanup; one owner at a time.
- Auth: `/api/ci/*` and `/api/artifacts/*` sit behind the shared guard
  from `add-machine-credentials` (`ci:run`, `artifacts:read`/`artifacts:write`
  per its registry); the CLI sends `Authorization: Bearer $OFFTAKE_TOKEN`
  when `OFFTAKE_TOKEN` is set. Until that change lands the routes behave
  like today's unauthenticated API. This change defines no token
  mechanics.

## Risks / Trade-offs

- [Concurrent edits with in-flight changes (`webapi.py`, compose, docs)]
  → tiny, additive diffs; D9 fixes the shared conventions; coordinate
  before applying.
- [Queued runs with no worker (profile off, or worker stopped)] →
  `auto` never delegates unless the heartbeat is fresh; explicit
  `delegated` against an unready stack exits 2 before creating anything
  (probe-first), so stranded queues require deliberately posting while a
  worker later dies — status stays observable as `queued`.
- [Worker crash mid-run leaves status `running` forever] → no
  server-side timeout/retry is invented (cancellation and job timeouts
  are CI-native per the wrapper checklist); the run id and heartbeat make
  it diagnosable; requeue-on-crash is future work.
- [Per-run `dbt deps` needs egress from the stack] → same requirement the
  stack's own DAG builds already have; a package-cache volume is a
  later optimization.
- [Large uploads on slow links] → 50 MiB decoded bound with a clear 413
  envelope; local mode remains the fallback under `auto`.
- [Same-PR concurrent runs share `offtake_ci_<pr>`] → identical to local
  semantics (idempotent overwrite, dbt Cloud parity); documented, not
  "fixed".
- [ui-api gains write access to the artifacts mount] → write surface is
  exactly the run/status directories; single-tenant, in-network stack;
  same concession `add-ci-event-ingress` already makes.
- [Report schema drift breaks external consumers] → schema committed and
  golden-tested; additive-only rule with version bump on breaking change
  (specs).

## Migration Plan

1. Land `schemas/` + the new routes (purely additive; nothing calls them).
2. Land CLI flags/commands — `auto` resolves to `local` everywhere the
   worker profile is off, so behavior is unchanged on existing stacks.
3. Enable the worker (`docker compose --profile runner up -d runner`) on
   a stack; verify a delegated run end to end; `--execution delegated`
   and `auto` now have somewhere to land.
4. Land templates + docs (`docs/ci.md` modes/decision rule/checklist,
   `docs/ui.md` endpoint table, wrapper templates).
   Rollback: stop the worker (topology reports not-ready → `auto` reverts
   to local); the endpoints and flags are additive and inert unused.

## Open Questions

- Status streaming (SSE) for the delegated poll: deferred — polling is
  the contract; streaming can be added additively later without touching
  these specs.
- Worker deployment shape under k8s belongs to `add-k8s-deployment`
  (Deployment vs Job); the pull protocol and files here are
  packaging-agnostic.