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

**Where the store lives.** `OFFTAKE_CREDENTIALS_FILE`, defaulting to
`$OFFTAKE_PROJECT_DIR/.offtake/credentials.json`. In compose the file sits
on the writable credentials mount (`./volumes/credentials` →
`/var/lib/offtake`, i.e. `/var/lib/offtake/credentials.json` inside the
`ui-api` container) because the project dir is read-only there (design D2).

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
| `ci:run` | trigger routes — `POST /api/jobs/{name}/run` |
| `agent:write` | trigger routes (agent surfaces, as they land) |
| `artifacts:read` | read routes — runs, artifacts, catalog |
| `agent:read` | agent read routes (MCP facade, as it lands) |
| `artifacts:write` | reserved — issueable, mapped to no route yet |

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
`POST /api/auth/login`) and nothing else. The `offtake ci *` commands never
call ui-api (design D7), so the pipeline itself needs no token — wire
`OFFTAKE_TOKEN` only into steps that hit the API.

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
the ui-api; the pipeline's own `offtake ci *` commands need no credential.
