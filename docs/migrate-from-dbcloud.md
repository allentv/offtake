# Migrate from dbt Cloud

Leave dbt Cloud in an afternoon, not a re-implementation: import the jobs,
seed prod state, move environments and secrets by hand, wire triggers in
your CI vendor, then gate decommissioning on a passing state-comparison
build. Every step below is an existing Offtake command — this runbook
composes them and adds no machinery.

## 1. Import the jobs

Get your dbt Cloud jobs as JSON — either export the job definitions from
the Cloud API (`GET /api/v4/projects/<project_id>/jobs/`) or let the
importer fetch them with `--cloud-token` + `--cloud-project-id` (see
`offtake import dbt-cloud-jobs --help` for both input paths), then run:

```bash
offtake import dbt-cloud-jobs --project <dir> --file export.json
```

- The output is `<dir>/offtake.jobs.yml`, the human-authored jobs file
  ([job-spec.md](job-spec.md) is the format reference); `--out <path>`
  writes it somewhere else instead.
- An existing output file is refused untouched (exit 2) unless you pass
  `--force`, which merges instead: imported jobs are upserted by `name`,
  hand-authored jobs are preserved, and re-running the same input is
  byte-identical.
- Exit 0 means the file was written. **Warnings on stderr are your review
  list**: every Cloud attribute is either mapped to a jobspec field or
  warned — nothing is dropped silently. Read every warning and edit
  `offtake.jobs.yml` as needed before you disable anything in Cloud.
- Pay attention to the prod-apply warnings: a job targeting `prod` is
  imported as `apply: true` with its `select` dropped (Offtake's prod
  jobs build `state:modified+` through the apply pool).

## 2. Seed prod artifacts

Before the first Offtake run exists there is no prod manifest, so state
comparison has nothing to defer to. Download `manifest.json` from dbt
Cloud's Artifacts API — the artifact set of the latest completed run of
your prod job:

```bash
curl -fsSL -H "Authorization: Bearer $DBT_CLOUD_TOKEN" \
  "https://cloud.getdbt.com/api/v2/accounts/$DBT_ACCOUNT_ID/jobs/$DBT_JOB_ID/artifacts/manifest.json" \
  -o manifest.json
offtake artifacts seed-state --project <dir> --file manifest.json
```

`seed-state` imports the download as the environment's state
(`<artifacts>/<project>/prod/manifest.json`; exit 2 if the manifest is
invalid or belongs to another project). `--env <name>` seeds a non-prod
environment and `--force` replaces existing state. Full semantics —
transports, the never-silently-replace rule — are in
[ci.md](ci.md#fresh-stack-recovery-no-prod-manifest-yet).

## 3. Environments and secrets — manual checklist

dbt Cloud environments and secrets do not travel through the jobs
export: their automation is post-MVP, so the importer *warns* instead of
translating. Each manual step below names the warning that flagged it —
match it against your import output (warnings read
`offtake: warning: job '<name>': <attribute>: <outcome>`).

| Manual step | The import warning that makes it manual |
|---|---|
| Recreate each Cloud environment's target and credentials as an Offtake `target` in `profiles.yml`, selected per job with `target:` | `job '<name>': environment_id: not imported: environment reference — migrate the environment manually` — environment definitions (warehouse connection, target name, custom env vars) live outside the jobs export |
| Move warehouse credentials to the Offtake stack: `OFFTAKE_WAREHOUSE_TYPE` (one of `duckdb`/`postgres`/`redshift`/`databricks`/`bigquery`/`snowflake`), `OFFTAKE_DB_*` ([architecture.md](architecture.md#environment-variables), [install.md](install.md)) | The same `environment_id` warning: Cloud stores the connection in the environment, not the job |
| Move secrets (dbt Cloud environment/project variables) into your deployment's environment or secret store ([kubernetes.md](kubernetes.md)) | A credential/secret-style key the importer doesn't recognize is named by the catch-all: `job '<name>': <key>: unsupported: not imported (unrecognized attribute)` — Offtake has no secret store to import into; `env_var()` reads the runtime environment |
| Confirm where deferral state comes from: `defer: true` (mapped from `deferring_environment_id`/`deferring_job_definition_id`/`run_compare_changes`) always defers against the prod manifest seeded in step 2 | `job '<name>': compare_changes_flags: not imported: Offtake CI always builds state:modified+` — Cloud's compare-changes flags have no Offtake equivalent to import |

Work through the list until every environments/secrets warning from your
import is accounted for. Nothing else needs manual translation —
everything else was mapped or warned in step 1.

## 4. CI triggers stay with your CI vendor

Offtake imports **no webhooks and no CI configuration** — by contract,
trigger wiring belongs to your CI vendor (GitHub Actions, Buildkite,
Woodpecker, …). The Cloud `triggers.*` entries warn for exactly this
reason. In your vendor's pipeline, replace the Cloud CI job with the
contract command on every pull request:

```bash
offtake ci run --project <dir> --pr 42
```

The parity map (PR trigger, status checks, cleanup on merge) is
[ci.md](ci.md); `offtake ci build` below is the piece of the contract the
rest of this runbook uses.

## 5. Verification gate

With jobs imported, artifacts seeded, and environments configured, prove
the state comparison end to end against the **seeded prod manifest**
before touching Cloud:

```bash
offtake ci build --project <dir>
```

After seeding, `ci build` runs
`dbt build --select state:modified+ --defer --state <prod>` exactly like
a fresh stack with a real prod state ([ci.md](ci.md#fresh-stack-recovery-no-prod-manifest-yet));
the exit-code contract is 0 = passed, 1 = test failure, 2 = config error.

**Cloud decommissioning is safe only after this gate passes.** A passing
build proves Offtake defers to the prod state downloaded from Cloud's
Artifacts API — the same comparison Cloud was doing. Only then disable
the dbt Cloud jobs you imported.
