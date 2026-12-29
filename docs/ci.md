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

## Reference pipeline

`pipelines/reference-ci.sh` runs the Cloud-replica flow when `PR_NUMBER` is
set, and the plain prepare/build/docs contract otherwise.
