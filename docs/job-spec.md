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
    apply: false           # optional; bool → prod-apply job (required with target: prod)
    approval_exempt: false # optional; bool, apply jobs only → run without the approval gate
  - name: ship            # manual-only apply demo (no schedule)
    target: prod
    apply: true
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
| `jobs[].apply` | bool | `false` | prod-apply job: `dbt build --select state:modified+ --defer --state <prod manifest> --target prod`, queued through the single-slot apply pool, publishes the new prod manifest on success |
| `jobs[].approval_exempt` | bool | `false` | apply jobs only: bypass the approval gate — the job's applies start immediately with no approval request (every other apply run holds at pending-approval until an admin decides) |

Unknown keys are rejected (fail fast, mirroring dbt v2's strict validation
philosophy).

## Validation rules

`parse_job_spec()` raises `JobSpecError` (CLI exit code **2**) when:

- `version` ≠ 1
- `project` missing or empty
- `jobs` missing or empty
- a job lacks `name`, names are duplicated, or unknown keys appear
- `schedule` is not exactly 5 whitespace-separated fields
- `freshness`, `docs_refresh`, `apply`, or `approval_exempt` is not a boolean
- a job targets `prod` without `apply: true` (only apply jobs may write prod)
- a job sets `apply: true` with any target other than `prod`
- a job sets `approval_exempt: true` without `apply: true` (only apply jobs are gated)

> **Migration note:** an existing spec with `target: prod` no longer
> validates — add `apply: true` to that job (or move it off `prod`).
> Dev/CI jobs are unaffected. Apply jobs always build
> `state:modified+`; `select` is not used for them.

> **`approval_exempt` back-compat:** the key was added to `version: 1` as
> an optional field — no version bump. Specs written before it validate
> as-is, and their apply jobs are gated (the default). Because unknown
> keys are rejected, an older Offtake build fails loudly on the key
> instead of silently running an ungated apply.

**Every problem is reported.** Validation collects each rule violation in
document (field) order — jobs in array order, then the order the rules run
within a job — instead of stopping at the first, so a single pass reports
the whole file. `str(JobSpecError)` joins the messages one per line (the
shape deploy-time validation has always raised), and the validate endpoint
returns them as an ordered `problems` list. Three structural failures still
stop on their own terms, because nothing beneath them can be evaluated: a
spec that is not a mapping, an unsupported `version`, and a missing or
non-list `jobs` key.

**Error context.** Every `JobSpecError` also carries structured context
alongside the messages: `field` names the path of the field that failed
(`version`, `project`, `jobs`, `jobs[0]`, `jobs[0].schedule`, …) — the
first one when several are reported — and YAML syntax failures (via
`parse_job_spec_text()`, which parses text as the API's validate endpoint
does) additionally carry the 1-based `line`/`column` where parsing stopped.
Messages, validation strictness, and the CLI exit-code contract below are
unchanged — the context is additive, for programmatic consumers.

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
