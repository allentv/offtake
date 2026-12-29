# Job spec reference (`version: 1`)

The job spec is the **orchestrator contract** (MVP-SCOPE §6.1): jobs are
declared once in YAML, and any `OrchestratorAdapter` renders them into its
primitives (Airflow DAGs today; Dagster later). Adapters receive a validated
`JobSpec` and never parse YAML themselves.

Schema implemented by `src/offtake/jobspec.py`.

## Location and naming

Convention: `offtake.jobs.yml` at the dbt project root (see
`examples/sample_project/offtake.jobs.yml`). Any path works — adapters are
given the file explicitly.

## Format

```yaml
version: 1                 # required; only 1 is accepted
project: offtake_sample    # required; non-empty string (logical project name)
jobs:                      # required; non-empty list
  - name: nightly          # required; unique within the file
    schedule: "0 3 * * *"  # optional; standard 5-field cron; omit = manual-only
    select: "tag:daily"    # optional; dbt selection syntax
    target: dev            # optional; dbt target (default: dev)
    full_refresh: false    # optional; bool → --full-refresh
    defer: false           # optional; bool → --defer (adapter supplies --state)
    freshness: false       # optional; bool → run `dbt freshness` after a successful build
    docs_refresh: false    # optional; bool → regenerate docs site after a successful run
```

## Fields

| Field | Type | Default | Maps to |
|---|---|---|---|
| `version` | int | — (required) | schema gate; unknown versions are rejected |
| `project` | string | — (required) | logical project name (artifact paths) |
| `jobs[].name` | string | — (required, unique) | DAG id |
| `jobs[].schedule` | 5-field cron | none (manual) | Airflow schedule |
| `jobs[].select` | string | none (full build) | `--select <value>` |
| `jobs[].target` | string | `dev` | `--target <value>` |
| `jobs[].full_refresh` | bool | `false` | `--full-refresh` |
| `jobs[].defer` | bool | `false` | `--defer` (adapter must also pass `--state`) |
| `jobs[].freshness` | bool | `false` | run `dbt freshness` after a successful build |
| `jobs[].docs_refresh` | bool | `false` | regenerate docs site after a successful run |

Unknown keys are rejected (fail fast, mirroring dbt v2's strict validation
philosophy).

## Validation rules

`parse_job_spec()` raises `JobSpecError` (CLI exit code **2**) when:

- `version` ≠ 1
- `project` missing or empty
- `jobs` missing or empty
- a job lacks `name`, names are duplicated, or unknown keys appear
- `schedule` is not exactly 5 whitespace-separated fields
- `freshness` or `docs_refresh` is not a boolean

## CLI exit-code contract (for CI)

| Code | Meaning |
|---|---|
| `0` | pass |
| `1` | dbt test/build failure |
| `2` | configuration or parse error (bad spec, missing dbt binary) |

## Evolution

Bumping `version` is a breaking change: update this reference, the schema in
`jobspec.py`, and the specs under `openspec/specs/` in the same change
(follow the OpenSpec workflow in `.agents/skills/`).
