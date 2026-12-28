# Architecture

Offtake's MVP is a single-host docker compose stack (MVP-SCOPE D4) that
replaces the platform layer of dbt Cloud around the free `dbt-oss` engine.
This document describes the components, the three data flows, and the
extension contracts. Scope decisions and rationale live in
[MVP-SCOPE.md](../MVP-SCOPE.md).

## Components

```mermaid
flowchart TB
    subgraph External["Outside the stack"]
        DEV["Developer"]
        CI["Any CI system<br/>(adapter: CLI contract)"]
    end

    subgraph Stack["docker compose — single host"]
        PROXY["proxy<br/>Caddy :8080"]
        subgraph Orch["Orchestrator"]
            AF["Airflow (LocalExecutor)<br/>scheduler + webserver"]
            APG[("Postgres 16<br/>Airflow metadata only")]
        end
        RUN["runner image<br/>offtake CLI + dbt-oss"]
        DOCS["static docs site"]
        OBJ[("RustFS :9000<br/>s3://offtake-artifacts/<br/>&lt;project&gt;/&lt;env&gt;/")]
        DW[("volumes/warehouse/<br/>DuckDB file")]
    end

    DEV --> PROXY
    CI -->|"offtake ci * (subprocess)"| RUN
    PROXY -->|"/airflow/"| AF
    PROXY -->|"/docs/"| DOCS
    AF -->|"renders DAGs from job specs;<br/>runs dbt in runner image"| RUN
    RUN -->|"push artifacts (D7)"| OBJ
    RUN --> DW
    RUN -.->|"dbt docs generate"| DOCS
    AF --> APG
```

| Component | Tech | Role | Port |
|---|---|---|---|
| `proxy` | caddy:2-alpine | Single entrypoint: `/airflow/` and `/docs/` (Caddyfile) | 8080 → 80 |
| `airflow` | apache/airflow (LocalExecutor) | Scheduling, manual triggers, run history | internal |
| `airflow-db` | postgres:16-alpine | Airflow metadata **only** — unrelated to dbt warehouse targets | internal |
| `runner` | built from `runner/` (`dbt-oss` + offtake) | Executes dbt; also the CI entrypoint | — |
| `rustfs` | rustfs/rustfs | S3-compatible object store: artifact state (D7), bucket `offtake-artifacts` | 9000 API, 9001 console |
| `rustfs-init` | runner image (`offtake artifacts ensure`) | Idempotent bucket bootstrap (`--profile tools`) | — |
| warehouse | bind mount `volumes/warehouse` | DuckDB file (D5) | — |

Notes:

- Postgres appears here solely as Airflow's metadata database. The *dbt*
  warehouse-target gap (no Postgres adapter in dbt v2, D6) is unaffected by it.
- The runner service is not started by default (`profiles: ["runner"]`); it is
  invoked via `docker compose run runner …` and by CI.
- Image pins live in `docker-compose.yml`; validating them (and evaluating
  Airflow 3.x vs 2.10) is milestone **M2/M1** — the stack has not been booted
  end-to-end yet.

## Data flows

### 1. Scheduled / manual run (post-M1)

1. A job spec (`offtake.jobs.yml`, §Contracts) is deployed by an orchestrator
   adapter — MVP's Airflow adapter renders each job as a DAG (M1).
2. Airflow schedules or accepts a trigger, starts the runner image with the
   project and volume mounts.
3. The runner invokes `dbt build` with the job's selection args.
4. `manifest.json` / `run_results.json` are written under
   `volumes/artifacts/<project>/<env>/` (contract D7).
5. Docs are regenerated; the static site under `volumes/docs/` updates.

### 2. CI (works today at the contract level)

Any pipeline runs the same three commands (`pipelines/reference-ci.sh`):

```bash
offtake ci prepare   # dbt deps + parse      → exit 2 on config/parse error
offtake ci build     # state:modified+ build → exit 1 on test/build failure
offtake docs build   # regenerate docs site
```

`ci build` reads the prod `manifest.json` from the artifact store and adds
`--defer --state <dir>`; if no prod manifest exists it warns and builds
everything (graceful degradation, MVP-SCOPE §8.5).

### 3. Docs

`dbt docs generate` writes the static site; the proxy serves it at `/docs/`.
Column-level lineage (requires `--static-analysis strict`) renders
automatically when the artifact is present.

## Interfaces (the pluggable seams)

### Orchestrator adapter — `src/offtake/orchestrators/`

```python
class OrchestratorAdapter(Protocol):
    def validate(self, spec: JobSpec) -> list[str]: ...
    def deploy(self, project: Path, spec: JobSpec) -> None: ...
    def trigger(self, job_name: str, overrides: dict | None = None) -> str: ...
    def status(self, run_id: str) -> str: ...  # queued|running|success|failed
```

Input is always a validated `JobSpec` (YAML, `version: 1`) — adapters never
parse YAML themselves. MVP ships the Airflow implementation (M1); a Dagster
adapter consumes the same specs unchanged.

### CI contract — `src/offtake/cli.py`

A stable CLI with documented exit codes (`0/1/2`). Concrete CI integrations
(GitHub Actions, Buildkite, GitLab) must be thin wrappers ≤ ~50 lines over
these commands — no CI-specific logic in Offtake itself.

### Warehouse targets — `src/offtake/profiles.py`

Targets are named output dicts rendered into `profiles.yml`, keyed by target
name. MVP renders DuckDB only; adding Databricks (GA in dbt v2) or Postgres
(when dbt-labs/dbt#13123 lands) is configuration through this seam.

### Artifact store — `src/offtake/artifacts.py`

```
<root>/<project>/<env>/manifest.json     # state comparisons, docs
<root>/<project>/<env>/run_results.json  # run outcomes
```

`root` = `$OFFTAKE_ARTIFACTS_ROOT`: a filesystem path (bind-mount mode) **or**
an `s3://bucket/prefix` URI — the compose stack ships **RustFS** as the object
store and sets the runner to `s3://offtake-artifacts`. `<project>` keys on the
**dbt project name** (`dbt_project.yml`), so host and container paths agree.

Commands: `offtake artifacts ensure` (bucket bootstrap, idempotent),
`offtake artifacts push` (publish a run's artifacts — prod/deploy pipelines).
Reads happen automatically: `ci build`/`ci run` fetch the prod manifest from
the store; a missing object degrades to a full build (warning), while store
connectivity failures are hard errors (exit 2). This layout is the foundation
for slim CI today and Cloud-migration importers later.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `OFFTAKE_PROJECT_DIR` | `.` | CLI `--project` default |
| `OFFTAKE_TARGET` | — | CLI `--target` default |
| `OFFTAKE_PROFILES_DIR` | project dir | CLI `--profiles-dir` default |
| `OFFTAKE_STATE_DIR` | `<artifacts>/<dbt-project-name>/prod` | CLI `--state-dir` default |
| `OFFTAKE_ARTIFACTS_ROOT` | `volumes/artifacts` (compose sets `s3://offtake-artifacts`) | artifact store root: path **or** `s3://bucket/prefix` |
| `AWS_ENDPOINT_URL` | — | boto3 endpoint (compose sets `http://rustfs:9000`) |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | — | store credentials (compose defaults: `offtake` / `offtake-secret`) |
| `OFFTAKE_DUCKDB_PATH` | `offtake.duckdb` | sample project profile |

## Milestone status

| Milestone | State |
|---|---|
| M0 — dbt-oss + DuckDB container spike | ✅ validated — runner image builds (`dbt-oss` installs), `ci prepare` + `ci build` pass in-container: 2 models, 6 tests on DuckDB |
| M1 — job specs → Airflow DAG factory | ⬜ interface defined, adapter not built |
| M2 — compose stack boots end-to-end | ⬜ files written, unvalidated |
| M3 — CI CLI contract | 🟡 scaffolded; unit-tested (mocked dbt) and exercised end-to-end in the runner container |
| M4 — docs integration + acceptance run | ⬜ not started |

Verification commands (`uv run pytest`, `docker compose config -q`) are in
[AGENTS.md](../AGENTS.md).
