# CI — the dbt Cloud CI job, replicated

`offtake ci run` reproduces what a dbt Cloud CI job does on every pull
request, using the same mechanics Cloud documents. This page is the parity
map and the wiring guide.

## Parity table

| dbt Cloud CI behavior | Offtake equivalent |
|---|---|
| Webhook from Git provider on PR open/push enqueues a CI run | Your CI system's native PR trigger (Woodpecker, GitHub Actions, Buildkite…) runs `offtake ci run --pr <n>` — one thin wrapper |
| Builds/tests **only changed + downstream** assets (`state:modified+`) | Identical flags: `--select state:modified+ --defer --state <prod manifest>` (default in `ci run`) |
| Defers to **production state** | Prod `manifest.json` from the artifact store (`--state-dir`, D7) |
| Ephemeral schema per PR: `dbt_cloud_pr_<job_id>_<pr_id>` | `offtake_ci_<pr>` — set by the CLI via `OFFTAKE_CI_SCHEMA`, rendered by `profiles.yml` |
| Isolation → **concurrent CI runs** for different PRs | Same: each PR builds into its own schema |
| **SQL linting** as a step before the build (v2: built-in `dbt lint`) | `dbt lint` runs first in `ci run`; opt out with `--skip-lint` |
| Status check posted to the PR | Your CI system's native pass/fail status (exit code contract 0/1/2) |
| Temporary schema **deleted on merge/close** | `offtake ci cleanup --pr <n>` |
| Smart cancellation of stale runs | Configure at the CI level (e.g. cancel superseded pipeline runs on new pushes) — Offtake doesn't control this |
| CI runs don't consume run slots | N/A — it's your infra |
| CI job executes on vendor-controlled infrastructure | `--execution delegated` — the stack's own runner container runs dbt with **server-held** profiles and warehouse credentials |
| A runner without warehouse/state access can't run the contract | `--execution delegated` needs only reach to `--api-url` (plus `OFFTAKE_TOKEN`); `--execution local` needs dbt + warehouse + state access |
| Where the job runs is fixed by the platform | `--execution auto` (default): one bounded reachability probe of the stack picks the mode — never CI-vendor identity |

## Execution modes — `--execution local|delegated|auto`

`offtake ci run` and `offtake ci build` accept `--execution`; omitting the
flag means `auto`. The mode never changes the meaning of any other
argument, and the exit-code contract (0/1/2) is identical in every mode.

| Mode | What happens | The invoking runner needs |
|---|---|---|
| `local` | The current behavior, verbatim: dbt runs on the invoking runner. **Never contacts the stack — not even a probe** | dbt, warehouse credentials, prod state access |
| `delegated` | Packs the project (tar.gz, excluding `.git`, `target`, `logs`, `dbt_packages`, `dbt_modules`, `__pycache__`, `.venv`, `*.duckdb`), `POST /api/ci/runs`, polls `GET /api/ci/runs/{run_id}` to a terminal state, writes `target/ci-run.json`. **No fallback:** an unready stack or a failed create exits 2 with the failure printed | network reach to `--api-url` (+ `OFFTAKE_TOKEN` when the stack enforces auth); no dbt, no warehouse credentials |
| `auto` (default) | One bounded probe decides: ready → `delegated`, otherwise `local` with one stderr line naming the deciding condition | either of the above |

**The exact `auto` decision rule** — a single attempt of
`GET {api-url}/api/ci/topology` with a 2-second timeout:

- **`delegated`** iff the probe answers HTTP 200 with
  `runner_available: true` **and** `warehouse_reachable: true`;
- **`local`** otherwise — timeout, connection refused/unreachable, any
  non-200, a malformed body or missing readiness fields, runner
  unavailable (stale worker heartbeat), or warehouse unreachable — with
  exactly one stderr line naming that deciding condition:

```text
offtake: auto -> local (runner unavailable)
offtake: auto -> delegated (runner available and warehouse reachable)
```

The rule reads nothing but that response: CI-vendor environment variables
(`GITHUB_ACTIONS`, `GITLAB_CI`, `JENKINS_URL`, …) never influence it, and
the stack holds no per-vendor configuration of any kind. After `auto` has
seen a ready stack, a create failure still exits 2 — there is no silent
local fallback once the decision was made.

**Warehouse connection** (both modes inherit it): `OFFTAKE_WAREHOUSE_TYPE`
selects the warehouse — unset/`duckdb` builds the DuckDB file and needs no
credentials; `postgres` needs `OFFTAKE_DB_HOST`, `OFFTAKE_DB_NAME`,
`OFFTAKE_DB_USER`, `OFFTAKE_DB_PASSWORD` (optionally `OFFTAKE_DB_PORT`,
`OFFTAKE_DB_SSLMODE`) available to whoever runs dbt; `databricks` needs
`OFFTAKE_DB_HOST`, `OFFTAKE_DB_NAME` (the catalog), `OFFTAKE_DB_TOKEN`
(personal access token), and `OFFTAKE_DB_HTTP_PATH` (SQL warehouse) — all
four, no defaults; `redshift` reuses the postgres connection variables and
their `PORT`/`SSLMODE` defaults; `bigquery` needs `OFFTAKE_DB_PROJECT`,
`OFFTAKE_DB_DATASET`, and `OFFTAKE_DB_KEYFILE` (service-account JSON path
inside the container, `method` fixed to `service-account`); `snowflake`
needs `OFFTAKE_DB_ACCOUNT`, `OFFTAKE_DB_WAREHOUSE`, `OFFTAKE_DB_NAME`,
`OFFTAKE_DB_USER`, `OFFTAKE_DB_PASSWORD` (optionally `OFFTAKE_DB_ROLE`).
An unknown type or a missing connection variable fails
before the build with the standard configuration error (exit 2; env table:
[architecture.md](architecture.md#environment-variables)).

Polling tolerates a bounded run of transient failures (3 consecutive →
exit 2 with the failure printed); terminal states map to exits exactly like
local runs (`passed` → 0, `failed` → 1, `error` → 2, taken from the API's
`exit_code`). A delegated `ci build` needs a PR identity for the
server-set schema: pass `--pr` or export `OFFTAKE_CI_SCHEMA`.

**`target/ci-run.json` — written only in delegated mode.** After any
terminal state is reached through the API, the CLI writes:

```json
{"v": 1, "run_id": "ci_0123456789abcdef01234567", "pr": 42, "command": "run", "status": "passed", "exit_code": 0}
```

- `v` — record contract version; `command` — `run` or `build`;
- `run_id` — the id wrappers pass to `ci report --run`;
- `status` — terminal `passed`/`failed`/`error`, `exit_code` 0/1/2.

Local runs never write the file, so a wrapper chains the report through it:

```bash
offtake ci run --pr "$PR_NUMBER"
offtake ci report --run $(jq -r .run_id target/ci-run.json) --format markdown
```

## The PR run

```bash
offtake ci run --project <dir> --pr 42
# 1. export OFFTAKE_CI_SCHEMA=offtake_ci_42  (inherited by dbt)
# 2. dbt lint          — code quality gate (dbt v2 built-in)
# 3. dbt deps && dbt parse — exit 2 on config/parse errors
# 4. dbt build --select state:modified+ --defer --state <prod> — into offtake_ci_42
```

Different PRs run concurrently without collision; the same PR re-runs rebuild
the same schema (idempotent overwrite).

## Fresh-stack recovery (no prod manifest yet)

Until the first successful apply publishes a prod manifest, state comparison
is unavailable: `ci build` warns and runs a full build (and apply fails with
an actionable error). To get slim CI behavior from day one, seed the state
from any dbt manifest you already have — a local `target/manifest.json` or
one downloaded from dbt Cloud's Artifacts API:

```bash
offtake artifacts seed-state --project <dir> --file /path/to/manifest.json
# writes <artifacts>/<project>/prod/manifest.json · exit 2 on a manifest
# that is invalid or belongs to another project
offtake artifacts seed-state ... --env <name>   # seed a non-prod environment
offtake artifacts seed-state ... --force        # replace existing state
```

After seeding, the next `ci build` runs
`--select state:modified+ --defer --state <prod>` as usual.

This is also the artifact step of the dbt Cloud migration — the runbook
([migrate-from-dbcloud.md](migrate-from-dbcloud.md)) feeds a Cloud
Artifacts API download into this exact command.

## Artifact transports — `--via store|api`

CI state and run artifacts resolve one layout — `<root>/<project>/<env>/`
(D7) — through one of two sanctioned transports. `--via` on
`artifacts push`, `artifacts seed-state`, and the prod-state fetch inside
`ci run`/`ci build` selects the transport (default: `store`); there is no
env-var switch, so the choice is explicit and reviewable in pipeline YAML.
Store-transport behavior is unchanged. An explicit `--state-dir` is a
local path and takes precedence over `--via` for state resolution.

| Path | Transport | Endpoint / location |
|---|---|---|
| `--via store` (default) | boto3 to the `s3://` root (`OFFTAKE_ARTIFACTS_ROOT`), or a filesystem root | `<root>/<project>/<env>/<name>` |
| `--via api` — publish | `POST /api/artifacts/{project}/{env}/{name}` | persists under the same D7 layout; used by `artifacts push` and `artifacts seed-state` |
| `--via api` — fetch | `GET /api/artifacts/{project}/{env}/{name}` | serves `manifest.json`, `run_results.json`, `catalog.json`; 404 envelope when absent |
| `--via api` — CI state | `GET /api/artifacts/{project}/prod/manifest.json` | `ci run`/`ci build` download the prod manifest into a temp dir as their `--state` |

Degradation and overwrite rules (API transport):

- **state fetch 404** → exactly the missing-manifest degradation: the build
  runs full with the existing warning;
- **state fetch transport failure or any other status** → exit 2, and dbt
  never runs;
- **push** uploads `manifest.json` first (then `run_results.json` and
  `catalog.json` when present); a manifest whose `metadata.project_name`
  does not match the project is rejected with the error envelope and
  nothing is written — the CLI prints the envelope message and exits 2, as
  does any non-2xx or transport failure;
- **seed-state** GETs first to keep the never-silently-replace rule:
  exists without `--force` → exit 2 with nothing written; exists with
  `--force` → replaced and the written location reported; absent → written
  and reported; transport failure → exit 2.

## Blast radius (selection persistence)

Every state-based build records dbt's own state diff next to its target
artifacts, so the control plane can answer "what will this PR break?" without
re-deriving it:

1. when a prod manifest is available, `offtake ci build` / `offtake ci run`
   run `dbt ls --select state:modified` and `state:modified+` against the same
   `--state` dir the build uses, writing `target/selection.json` as
   `{"modified": [unique ids…], "modified_downstream": [unique ids…]}`;
2. the run's finalization snapshot copies `selection.json` alongside
   `manifest.json` / `run_results.json`;
3. `GET /api/runs/{run_id}/blast-radius` and the Lineage screen read that
   file (`docs/ui.md`).

Recording is best-effort: a failing `dbt ls` logs a warning and the build
proceeds — the run then simply has no blast radius. A full build (no state
manifest) records nothing. Inside Airflow the same recording runs through the
state-carrying bash commands, which chain `offtake selection record` ahead of
`dbt build` with the build's own state dir:

```bash
offtake selection record --project <dir> --state-dir <prod manifest dir>
# 0 → target/selection.json written · 2 → config error (no/s3 state dir, missing dbt)
```

Because the selection *is* dbt's `state:modified` answer, dbt's own
[state-comparison caveats](https://docs.getdbt.com/reference/node-selection/state-comparison-caveats)
apply verbatim — `var`/`env_var` changes and formatting-only edits may not
register as modified. The UI never claims more accuracy than the build it
describes.

## Cleanup on merge/close

```bash
offtake ci cleanup --project <dir> --pr 42   # drop schema if exists — idempotent
```

This calls `dbt run-operation offtake_drop_ci_schema`, so **the project must
define that macro**. Copy it from the sample project
(`examples/sample_project/macros/offtake_ci.sql`), which also ships a
`generate_schema_name` override so the schema name is used *exactly* (Cloud
convention) instead of dbt's default `target_` prefix.

Wiring cleanup to PR close depends on your CI: Woodpecker has no native
"PR closed" trigger, so pick one of:

1. a tiny webhook forwarder (GitHub `pull_request: closed` → Woodpecker API /
   direct `offtake ci cleanup`),
2. a nightly sweep over open PRs' schemas,
3. manual/API invocation.

A CI system that can POST a signed event on close needs none of these:
deliver `pr.closed` to [`POST /api/events`](#event-ingress) and the stack
runs the cleanup above itself, reporting the exit code in the response.
Whether a given CI system *can* wire that way (the capability matrix),
the nightly-sweep fallback for systems that cannot, and the wrapper
checklist are owned by the `ci/runner-topology` capability
(`add-ci-runner-topology`) — see
[Self-hosted runner capability expectation](#self-hosted-runner-capability-expectation)
and [Conforming wrapper checklist](#conforming-wrapper-checklist).

## Event ingress — POST /api/events {#event-ingress}

One CI-agnostic, signed endpoint reports PR lifecycle events to the stack:
`POST /api/events` with `Content-Type: application/json`. The server holds
**no per-vendor configuration** — any CI system that knows the shared
secret can call it (the webhook-secret scheme).

### Envelope

Validated against the committed schema
`src/offtake/schemas/event-envelope-v1.json`:

| field | type | notes |
| --- | --- | --- |
| `v` | integer | envelope version; must be `1` (else `unsupported_version`) |
| `type` | string | `pr.opened`, `pr.pushed`, `pr.closed` (else `unknown_event_type`) |
| `id` | string, non-empty | sender-unique — the idempotency key (use a run id or UUID) |
| `occurred_at` | string | RFC 3339 timestamp of the event |
| `payload.pr` | integer ≥ 1 | pull request number |
| `payload.branch` | string | PR head branch |
| `payload.commit` | string | commit SHA the event refers to |
| `payload.project` | string | dbt project name (one path segment) |
| `payload.merged` | boolean | **required when `type` is `pr.closed`** |

Unrecognized extra fields are ignored within a supported version, so
newer senders stay compatible with this server.

### Signing a delivery

| header | value |
| --- | --- |
| `Content-Type` | `application/json` (anything else → 415) |
| `X-Offtake-Timestamp` | current time in Unix seconds |
| `X-Offtake-Signature` | `sha256=<hex>` — HMAC-SHA256 of `"<timestamp>.<raw body>"` |

The secret is the deployment-wide `OFFTAKE_EVENTS_SECRET` (the `ui-api`
service's env in `docker-compose.yml`): store it in your CI system's own
secret store, never in the pipeline YAML. The server verifies the
signature **before parsing the body**, then requires the timestamp to be
within **±300 seconds** of its clock — sign, then deliver immediately.
Recipe:

```python
import hashlib, hmac, json, time

body = json.dumps(event, separators=(",", ":")).encode("utf-8")
timestamp = str(int(time.time()))
signature = "sha256=" + hmac.new(
    SECRET.encode("utf-8"), timestamp.encode("utf-8") + b"." + body, hashlib.sha256
).hexdigest()
# POST with headers: Content-Type: application/json,
#   X-Offtake-Timestamp: <timestamp>, X-Offtake-Signature: <signature>
```

Illustrative GitHub Actions step for a merged close:

```yaml
on:
  pull_request:
    types: [closed]

jobs:
  offtake-events:
    if: github.event.pull_request.merged == true
    runs-on: ubuntu-latest
    steps:
      - name: Sign and POST pr.closed
        env:
          SECRET: ${{ secrets.OFFTAKE_EVENTS_SECRET }}
          EVENTS_URL: ${{ vars.OFFTAKE_EVENTS_URL }}   # e.g. http://localhost:8080/api/events
        run: |
          body=$(jq -cn \
            --arg commit "${{ github.event.pull_request.head.sha }}" \
            --arg branch "${{ github.event.pull_request.head.ref }}" \
            --arg project "${{ vars.OFFTAKE_PROJECT_NAME }}" \
            --arg id "gh-run-${{ github.run_id }}" \
            --argjson pr "${{ github.event.pull_request.number }}" \
            '{v: 1, type: "pr.closed", id: $id, occurred_at: (now | todate),
              payload: {pr: $pr, branch: $branch, commit: $commit,
                        project: $project, merged: true}}')
          ts=$(date +%s)
          sig=$(printf '%s.%s' "$ts" "$body" | openssl dgst -sha256 -hmac "$SECRET" -hex | sed 's/.* //')
          curl -fsS -X POST "$EVENTS_URL" \
            -H 'Content-Type: application/json' \
            -H "X-Offtake-Timestamp: $ts" \
            -H "X-Offtake-Signature: sha256=$sig" \
            --data-binary "$body"
```

### Responses

Success is HTTP 200:

```json
{"event_id": "gh-run-1234", "duplicate": false, "action": {"kind": "schema_cleanup", "exit_code": 0}}
```

- `action` appears only for `pr.closed` with `merged: true`; its
  `exit_code` is the CLI's 0/1/2 contract (0 runs the drop, non-zero is
  reported as an error below).
- `pr.opened`, `pr.pushed`, and `merged: false` closes are recorded
  durably under `<artifacts-root>/_events/<project>/<event-id>.json` with
  no side effect, so later runs and audit entries can be attributed to a
  commit.
- Re-delivering the same `id` replays the stored outcome with
  `duplicate: true` and dispatches nothing. A failed delivery never
  consumes the id, so retrying it is safe (cleanup itself is idempotent).

Failures use the uniform error envelope
`{"error": {"code", "message"}}`:

| code | status | when |
| --- | --- | --- |
| `method_not_allowed` | 405 | the path accepts POST only |
| `unsupported_media_type` | 415 | `Content-Type` is not `application/json` |
| `events_disabled` | 503 | `OFFTAKE_EVENTS_SECRET` unset — the endpoint fails closed |
| `invalid_signature` | 401 | missing or wrong signature/timestamp header |
| `stale_timestamp` | 401 | timestamp more than 300 s from server time |
| `invalid_envelope` | 400 | body fails the envelope schema |
| `unsupported_version` | 400 | `v` is not `1`; the message names the supported version |
| `unknown_event_type` | 400 | `type` is not a defined event type |
| `action_failed` | 500 | cleanup exited non-zero; message names the PR and exit code |
| `event_store_unavailable` | 500 | the event record could not be written |

Both 500 codes leave the `id` retry-eligible.

## Required profile wiring

```yaml
# profiles.yml
dev:
  type: duckdb            # or databricks, …
  schema: "{{ env_var('OFFTAKE_CI_SCHEMA', 'main') }}"
```

The CLI sets `OFFTAKE_CI_SCHEMA`; without this line the isolation does
nothing, so treat it as part of the contract.

## Exit codes (unchanged)

| Code | Meaning |
|---|---|
| `0` | pass |
| `1` | dbt lint/test/build failure |
| `2` | configuration or parse error (bad spec, missing dbt binary) |

## Machine credentials — local-operator bootstrap

Programmatic clients (CI jobs, scripts) authenticate to the ui-api with
**machine credentials**: `otk_<id>_<secret>` tokens backed by one hashed
store. The `offtake credentials` CLI reads and writes that store file
directly on any host that has it — no API token needed to get one (design
D5), so a local operator can bootstrap CI with zero network.

**Where the store lives.** At `<root>/control-plane/credentials.json`,
derived from the artifact store root (`$OFFTAKE_ARTIFACTS_ROOT` — a
filesystem path or an `s3://` prefix), so the CLI works unchanged against
an object-backed stack. `OFFTAKE_CREDENTIALS_FILE` overrides the location
with an explicit path or `s3://` URI (the legacy form); a pre-existing
file at the old default is copied into the store once at boot, only when
the store key is absent.

### The four commands

```bash
# issue — the token is printed ALONE on stdout, exactly once; capture it:
export OFFTAKE_TOKEN=$(offtake credentials issue \
  --name ci --scope ci:run --subject offtake)

offtake credentials list          # metadata only — never prints a token
offtake credentials rotate <ID>   # new secret, same id/name/scopes — token printed once
offtake credentials revoke <ID>   # invalid from the very next request
```

The compose bootstrap is the **canonical issuance path** — it runs inside
the container whose env already points at the mounted store:

```bash
docker compose exec ui-api offtake credentials issue \
  --name ci --scope ci:run --subject offtake
# capture (use -T: compose exec allocates a TTY, whose \r would corrupt
# the captured token):
export OFFTAKE_TOKEN=$(docker compose exec -T ui-api offtake credentials issue \
  --name ci --scope ci:run --subject offtake)
```

`--scope` is repeatable (`--scope a --scope b`). `--subject` names the
identity the credential acts as and defaults to `--name`; the subject must
hold a role to do anything — compose seeds `OFFTAKE_BOOTSTRAP_ADMINS`
(default `offtake`) as admin on first boot against an empty role store,
which is why the line above subjects the credential to `offtake`. A request
is admitted only when the token's scopes cover the route **and** the
subject's role grants the route's permission: effective authority is
scopes ∩ roles (design D3).

### Token handling

- The token (on `issue` and `rotate`) is printed **once**, alone on stdout —
  capture it immediately (`TOKEN=$(…)`). Only a `sha256` hash of the secret
  is stored; the plaintext exists nowhere on disk.
- Mask it in your CI secret store and in build logs; never commit it.
- `rotate` replaces the secret in place (same id/name/scopes) — the old
  token stops validating on its next request. `revoke` kills it immediately.
  Both are visible to the running server without a restart (below).

### Storage semantics

The server re-reads the store file whenever its mtime changes, so a CLI
issue/rotate/revoke takes effect **without restarting ui-api**.

### Scopes

| Scope | What it opens |
|---|---|
| `ci:run` | trigger routes — `POST /api/jobs/{name}/run`, `POST /api/ci/runs` (delegated CI create) |
| `agent:write` | trigger routes (agent surfaces, as they land) |
| `artifacts:read` | read routes — runs, artifacts, catalog, `GET /api/ci/topology` + `GET /api/ci/runs/{id}` (delegated status) |
| `agent:read` | agent read routes (MCP facade, as it lands) |
| `artifacts:write` | artifact writes — `POST /api/artifacts/{project}/{env}/{name}` |

The registry is fail-closed: a protected route with no registered scope
admits no bearer credential (403 `insufficient_scope`), and an unknown
scope name on `issue` exits `2` and creates nothing.

### Exit codes (credential commands)

| Code | Meaning |
|---|---|
| `0` | success |
| `2` | config/usage failure: unknown scope, unknown credential id, or a missing store file (`list`/`revoke`/`rotate` never create one; `issue` does) |

## Calling the API from CI — `OFFTAKE_TOKEN`

`OFFTAKE_TOKEN` is the **sole programmatic credential** for the ui-api.
Machines authenticate with a bearer token (or a session cookie from
`POST /api/auth/login`) and nothing else. The `--execution local` path
never calls ui-api, but `auto`'s reachability probe and the `delegated`
path do — when the stack enforces auth, wire `OFFTAKE_TOKEN` into the step
that runs `offtake ci run|build` (and into any other step that hits the
API directly).

**1. Issue a credential** via the compose bootstrap (section above):

```bash
export OFFTAKE_TOKEN=$(docker compose exec -T ui-api offtake credentials issue \
  --name ci --scope ci:run --subject offtake)
# otk_… printed once — store it in the CI secret store, masked
```

**2. Export it** in the step that calls the API. Treat it like any secret:
mask it in logs and don't echo it on a line that gets printed:

```bash
export OFFTAKE_TOKEN="otk_…"   # from the CI secret store — never committed
```

**3. Trigger a run** — job `on-demand` from
`examples/sample_project/offtake.jobs.yml` — through the compose proxy
(Caddy publishes the API at `http://localhost:8080/api/…`; a bare
`python -m offtake.webapi` outside compose listens on `:8081`):

```bash
curl -sS -X POST -H "Authorization: Bearer $OFFTAKE_TOKEN" \
  http://localhost:8080/api/jobs/on-demand/run
# {"run_id": "on-demand__20261230T190914883736"}
```

**4. Without the token** the identical request is rejected:

```bash
curl -sS -X POST http://localhost:8080/api/jobs/on-demand/run
# {"error": {"code": "unauthorized", "message": "authentication required"}}
```

Basic auth is never client auth: sending the Airflow REST password
(`OFFTAKE_AIRFLOW_API_PASSWORD`) as HTTP Basic gets the same 401 — machines
use sessions or bearer tokens only, and that password stays server-side
between ui-api and Airflow (env table:
[architecture.md](architecture.md#environment-variables)).

## Reference pipeline

`pipelines/reference-ci.sh` runs the Cloud-replica flow when `PR_NUMBER` is
set, and the plain prepare/build/docs contract otherwise. It exports
`OFFTAKE_TOKEN` (from the CI secret store) for any extra step that calls
the ui-api; the pipeline's own `offtake ci *` commands authenticate with it
only when `auto`'s probe or a delegated run reaches the stack — never for
`--execution local`. Export `OFFTAKE_EXECUTION` (`local`/`delegated`/`auto`)
to pin the mode; unset, the CLI's `auto` default applies.

## Reference wrappers — copy, don't import

The reference bundle is **templates to copy**, not dependencies to import:
there is nothing to publish for import, nothing to register, and every
example below is plain pipeline YAML over the same `offtake ci *` contract.

### GitHub Actions — composite template

Copy `pipelines/github-actions/offtake-ci/` into your repository as
`.github/actions/offtake-ci/` and reference it as
`uses: ./.github/actions/offtake-ci`. It is a template, not a published
action — the file's header comment carries a complete example workflow,
including the PR-close cleanup job (checklist (c)):

| input | drives | default |
|---|---|---|
| `pr` | `--pr` | required |
| `execution` | `--execution` | `auto` |
| `project` | `--project` | `.` |
| `api-url` | `--api-url` | `http://localhost:8080` |
| `token` | `OFFTAKE_TOKEN` in the step env | empty — wire your secret |
| `skip-lint` | `--skip-lint` | `false` |

Its steps gate exactly on the contract: `offtake ci run` propagates the
CLI's exit code as the step's result (exit 2 is annotated distinctly as a
configuration error), then `offtake ci report` renders the markdown —
chaining `--run $(jq -r .run_id <project>/target/ci-run.json)` when the
run was delegated, falling back to `--from <project>/target` when the
local workspace already holds the artifacts — and a final best-effort
step posts it with `gh pr comment --body-file` (tolerated to fail: fork
PRs get a read-only token).

### Buildkite — sketched `pipeline.yml`

```yaml
# offtake:buildkite-example — sketched Buildkite pipeline for docs/ci.md
steps:
  - label: "offtake ci run"
    key: ci-run
    command: |
      offtake ci run --pr "$BUILDKITE_PULL_REQUEST" \
        --project "${OFFTAKE_PROJECT_DIR:-.}" \
        --api-url "$OFFTAKE_API_URL" \
        --execution "${OFFTAKE_EXECUTION:-auto}"

  - label: "offtake ci report"
    key: ci-report
    depends_on: ci-run
    allow_dependency_failure: true
    command: |
      target="${OFFTAKE_PROJECT_DIR:-.}/target"
      if [ -f "$target/ci-run.json" ]; then
        offtake ci report --run "$(jq -r .run_id "$target/ci-run.json")" \
          --api-url "$OFFTAKE_API_URL" --format markdown > "$target/ci-report.md"
      elif [ -f "$target/run_results.json" ]; then
        offtake ci report --from "$target" --format markdown > "$target/ci-report.md"
      fi

  - label: "PR comment"
    depends_on: ci-report
    allow_dependency_failure: true
    command: |
      target="${OFFTAKE_PROJECT_DIR:-.}/target"
      if [ -n "$BUILDKITE_PULL_REQUEST" ] && [ -s "$target/ci-report.md" ]; then
        # best-effort; Buildkite marks the step's own exit code either way
        buildkite-agent annotate "$(cat "$target/ci-report.md")" --style info || true
      fi
```

The run step's exit code **is** the pipeline's result: Buildkite fails the
step on 1 and on 2 alike, and the log plus exit code distinguish a dbt
failure from a configuration error (checklist (b)).

## Conforming wrapper checklist

A wrapper conforms to the Offtake CI contract when it:

(a) maps the pipeline's PR identity to `--pr <n>`;
(b) propagates the CLI's exit codes 0/1/2 unchanged as the pipeline's
    result — an exit 2 surfaces as a configuration error, not a test failure;
(c) wires PR-close cleanup to `offtake ci cleanup` or `POST /api/events`;
(d) delegates cancellation to the CI-native mechanism — Offtake defines none;
(e) supplies `OFFTAKE_TOKEN` and the stack endpoint from the CI's secret
    store; and
(f) passes `--execution` explicitly or leaves the `auto` default.

### Self-hosted runner capability expectation

What a runner needs depends only on the execution mode (see **Execution
modes — `--execution …`** above):

- **`local`** — dbt available, warehouse credentials, and prod-state
  (artifact) access: the full contract runs where the code is checked out;
- **`delegated`** — only network reach to the stack endpoint plus
  `OFFTAKE_TOKEN`: no dbt, no warehouse credentials, no state access.

### Anti-goal: vendor invisibility

There is **no server-side CI adapter registry**, no registration step, no
plugin API, and no per-vendor configuration surface: adapter selection
lives entirely in the caller's pipeline YAML — the examples above are just
YAML over the CLI. The API cannot tell which CI system called it, and
must not try to.

## CI report — `offtake ci report`

`offtake ci report` turns a run's artifacts into the stable, machine-readable
CI report — the sanctioned deep-integration surface for PR comments and any
external tooling (Jenkins plugins and the like). Exactly one origin:

- `--from <dir>` (default `target/`) — read `run_results.json` plus an
  optional `selection.json` from a directory;
- `--run <id>` — fetch both via `GET {api-url}/api/runs/{id}/artifacts/…`,
  where the API base is `--api-url` (env `OFFTAKE_API_URL`, default
  `http://localhost:8080`).

**Schema.** `--format json` (the default) emits a document conforming to the
committed JSON Schema `schemas/ci-report.schema.json` — additive-only within
a `schema_version`, breaking changes bump the version. Fields:

| field | type | meaning |
| --- | --- | --- |
| `schema_version` | integer | report contract version (`1` today) |
| `project` | string | dbt project identity (`dbt_project.yml` name) |
| `pr` | integer \| null | PR number; null when not a PR run (flag `--pr`, else derived from `OFFTAKE_CI_SCHEMA`) |
| `verdict` | `pass` \| `fail` | `fail` iff any result status is `fail` or `error` |
| `results[]` | array | one entry per node: `unique_id`, `status`, `message` (null when absent) |
| `counts` | object | `total`, `pass`, `fail`, `error`, `warn`, `skipped`, `other` |
| `selection` | object \| null | `modified` and `modified_downstream` unique-id arrays; null when unrecorded |
| `generated_at` | string | ISO 8601 UTC timestamp of generation |

**Exit contract.** The command exits 0 whenever it produces the report — a
failed run still reports successfully — and 2 when an input is missing or
unparseable, naming the offending input on stderr. `--format markdown`
renders exactly the same data (verdict, counts, failing nodes, selection
rows) and adds nothing to it.

**Wrapper usage.** After a delegated run the CLI has written
`target/ci-run.json`, so a wrapper chains the report through its run id:

```bash
offtake ci run --pr "$PR_NUMBER"
offtake ci report --run $(jq -r .run_id target/ci-run.json) --format markdown
```

For a local run the artifacts are already in the workspace, so the default
origin needs no flags:

```bash
offtake ci report --format json          # reads target/run_results.json (+ selection.json)
```
