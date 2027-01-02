# Architecture

Offtake's MVP is a single-host docker compose stack (MVP-SCOPE D4) that
replaces the platform layer of dbt Cloud around the free `dbt-oss` engine.
This document describes the components, the three data flows, and the
extension contracts. Scope decisions and rationale live in
[MVP-SCOPE.md](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md).

**Packaging:** compose is the MVP/dev path above; the production path is the
Helm chart (`charts/offtake/`) — the same component graph deployed
statelessly behind one entrypoint, with Postgres/object store/warehouse as
operator-provided services, credentials as secrets, and no
PersistentVolumeClaims ([kubernetes.md](kubernetes.md)). The chart's values
map 1:1 onto the env contract in the table below, so both paths stay thin
over one contract.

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
            AF["Airflow (LocalExecutor)<br/>scheduler + webserver<br/>DAGs discovered at re-parse from the<br/>mounted offtake.jobs.yml — no generated files"]
            APG[("Postgres 16<br/>Airflow metadata only")]
        end
        RUN["runner image<br/>offtake CLI + dbt-oss"]
        DOCS["static docs site"]
        OBJ[("RustFS :9000<br/>s3://offtake-artifacts/<br/>&lt;project&gt;/&lt;env&gt;/")]
        DW[("volumes/warehouse/<br/>DuckDB file")]
    end

    DEV --> PROXY
    CI -->|"offtake ci * (subprocess)"| RUN
    PROXY -->|"/"| UI["control-plane UI<br/>web/dist (SPA)"]
    PROXY -->|"/api/"| API["ui-api<br/>python -m offtake.webapi :8081"]
    API -->|"/api/v1 (Basic auth)"| AF
    PROXY -->|"/airflow/"| AF
    PROXY -->|"/docs/"| DOCS
    AF -->|"dbt build + freshness<br/>run in-container via dbt-oss"| DW
    AF -.->|"apply: read + publish<br/>prod state (D7)"| OBJ
    RUN -->|"push artifacts (D7)"| OBJ
    RUN --> DW
    RUN -.->|"dbt docs generate"| DOCS
    AF -.->|"docs_refresh: generate + publish ($OFFTAKE_DOCS_DIR)"| DOCS
    AF --> APG
```

| Component | Tech | Role | Port |
|---|---|---|---|
| `proxy` | caddy:2-alpine | Single entrypoint: `/` (control-plane UI), `/api/`, `/airflow/`, `/docs/` (Caddyfile; see [ui.md](ui.md)) | 8080 → 80 |
| `ui-api` | built from `runner/Dockerfile` (`python -m offtake.webapi`: FastAPI app + uvicorn, one worker) | Control-plane JSON API for the UI: declarative routers behind one ordered auth guard, job specs, run-history proxy to Airflow, run snapshots/lineage/freshness/catalog from the artifact store (`$OFFTAKE_ARTIFACTS_ROOT`); coordination state (approvals, CI staging, D7 transport) and the operational stores (roles, devices, credentials, audit) through the same store root (`control-plane/` keys) — no shared mount; generated OpenAPI contract at `/api/openapi.json` + `/api/docs` | internal 8081 |
| `airflow` | derived image (`airflow/Dockerfile`): `apache/airflow:2.10.5` + `dbt-oss` + offtake, LocalExecutor | Scheduling, manual triggers, run history; DAG tasks run dbt in-container; a fixed `offtake` REST API user (env-configured password, `OFFTAKE_AIRFLOW_API_PASSWORD`) is created at startup | internal |
| `airflow-db` | postgres:16-alpine | Airflow metadata **only** — unrelated to dbt warehouse targets | internal |
| `runner` | built from `runner/` (`dbt-oss` + offtake) | CI execution worker: default command `offtake ci worker` runs the worker loop for delegated runs — a pull-based claim of queued CI runs off the store root, then `ci run`/`ci build` in a per-run workspace; manual one-offs still run dbt via `docker compose run runner <args>`. DAG tasks do not use it (they run in `airflow`, D2) | — |
| `rustfs` | rustfs/rustfs | S3-compatible object store: artifact state (D7), bucket `offtake-artifacts` | 9000 API, 9001 console |
| `rustfs-init` | runner image (`offtake artifacts ensure`) | Idempotent bucket bootstrap — a default one-shot `up -d` runs it and ui-api waits for its success (the control plane reads the store at boot) | — |
| warehouse | bind mount `volumes/warehouse` | DuckDB file (D5) | — |

Notes:

- Postgres appears here solely as Airflow's metadata database. The *dbt*
  warehouse-target gap (no Postgres adapter in dbt v2, D6) is unaffected by it.
- The runner service is not started by default (`profiles: ["runner"]`), so
  default stacks stay local-mode (no worker → `auto` resolves to `local`);
  enable it with `docker compose --profile runner up -d runner` to run the
  CI worker loop for delegated runs. One-off commands override the default
  worker command: `docker compose run runner <args>` — CI invokes it this way.
- Image pins live in `docker-compose.yml` and `airflow/Dockerfile`. The pin
  itself is evaluated: **Airflow 2.10.5** is pinned and its derived image
  (dbt-oss + offtake) builds. Evaluating **Airflow 3.x** remains future work —
  every Airflow-specific call lives in the adapter module and
  `dags/offtake_jobs.py`, so a version bump touches one layer. The stack has
  not been booted end-to-end yet (acceptance pending).

## Data flows

### 1. Scheduled / manual run

1. A job spec (`offtake.jobs.yml`, §Contracts) is validated and reconciled by
   an orchestrator adapter — MVP's Airflow adapter renders one DAG per job at
   Airflow's DAG re-parse (M1).
2. Airflow schedules or accepts a trigger and runs the job's dbt command
   inside its own container: the derived `airflow/Dockerfile` image
   (apache/airflow + dbt-oss + offtake) ships dbt for exactly this (design
   D2). The `runner` image is not involved — it stays the CI/manual
   entrypoint.
3. The in-container task invokes `dbt build` with the job's selection args; a
   failure on the task's final attempt fires the alert callback
   ([alerting.md](alerting.md)). Jobs declared `apply: true` render the
   serialized prod-write chain instead of a plain build — flow 4 below.
4. `manifest.json` / `run_results.json` are written under
   `<root>/<project>/<env>/` (contract D7; `root` = `$OFFTAKE_ARTIFACTS_ROOT`,
   filesystem or `s3://`).
5. Docs are regenerated and published: `offtake docs build` copies the
   freshly generated site into `$OFFTAKE_DOCS_DIR` (compose: `/workspace/docs`
   on the `airflow` service — the `./volumes/docs` mount the proxy serves at
   `/docs/`), replacing stale content. Publication happens only after a
   successful generate; a failed run leaves the served site untouched.

### 2. CI (works today at the contract level)

Any pipeline runs the same three commands (`pipelines/reference-ci.sh`):

```bash
offtake ci prepare   # dbt deps + parse      → exit 2 on config/parse error
offtake ci build     # state:modified+ build → exit 1 on test/build failure
offtake docs build   # regenerate docs site
```

`ci build` reads the prod `manifest.json` from the artifact store and adds
`--defer --state <dir>`; if no prod manifest exists it warns and builds
everything (graceful degradation, MVP-SCOPE §8.5). A fresh stack can seed
that first manifest without waiting for an apply:
`offtake artifacts seed-state --project <dir> --file <manifest.json>`
imports any dbt manifest (local build or dbt Cloud download) into
`<artifacts>/<project>/prod/` — exit 2 on invalid or foreign-project
manifests, `--force` to replace existing state (docs/ci.md).

### 3. Docs

`dbt docs generate` writes the static site into `<project>/target/`; when
`OFFTAKE_DOCS_DIR` is set, `offtake docs build` publishes it there after a
successful generate — replacing the previous site, and never on a failed
generate. Compose sets it to `/workspace/docs` on the `airflow` and `runner`
services, the `./volumes/docs` mount the proxy serves at `/docs/`; with the
variable unset the command only generates, exactly as before. Column-level
lineage (requires `--static-analysis strict`) renders automatically when the
artifact is present.

### 4. Dev builds → apply queue → serialized prod write

Dev runs are parallel and isolated; prod has exactly one, serialized, writer:

```mermaid
flowchart LR
    DEV["dev builds<br/>OFFTAKE_DEV_USER=&lt;user&gt;<br/>parallel, own DuckDB file"] -.->|"state compare<br/>(dev-<user> baseline)"| Q
    subgraph POOL["offtake_prod_apply pool — 1 slot (FIFO)"]
        Q["apply runs queue<br/>in request order"]
    end
    Q --> F["fetch prod manifest<br/>D7 &lt;project&gt;/prod"] --> B["dbt build --select state:modified+<br/>--defer --state … --target prod"] --> P["publish target/manifest.json<br/>as new prod manifest"]
    P -.->|"next apply compares<br/>against this"| Q
```

1. **Dev parallel:** a run with an explicit identity (`OFFTAKE_DEV_USER`)
   renders its own workspace — schema `dbt_<user>`, file
   `<warehouse root>/dev/<user>.duckdb` — so concurrent dev builds never
   contend on DuckDB's single-writer lock, never see each other's objects,
   and (structurally, through the profiles renderer) can never reach the
   prod target. Artifacts persist under `<project>/dev-<user>/` (D7).
   Without an identity nothing changes: the non-personal `ci`/`dev` target
   as before.
2. **Apply queue:** only an apply job writes prod (`apply: true` ⇔
   `target: prod`, validated in the job spec). All its tasks render on pool
   `offtake_prod_apply` with `OFFTAKE_APPLY_POOL_SLOTS` slots (compose
   default `1`), so applies execute one at a time in request order while
   dev/CI tasks stay unbounded.
3. **Serialized prod write + manifest refresh:** each apply fetches the
   current prod manifest from the artifact store (actionable failure when
   absent — never a silent full build), runs the state-compare build, and
   on success publishes its `target/manifest.json` as the new
   `<project>/prod` manifest. The next queued apply therefore compares
   against the previous apply's result — **last writer wins**. A failed
   apply is recorded as failed, keeps the last-good manifest, and releases
   the slot to the next apply.

## Interfaces (the pluggable seams)

### Orchestrator adapter — `src/offtake/orchestrators/`

```python
class OrchestratorAdapter(Protocol):
    def validate(self, spec: JobSpec) -> list[str]: ...
    def deploy(self, project: Path, spec: JobSpec) -> None: ...  # validate + reconcile; writes no files
    def trigger(self, job_name: str, overrides: dict | None = None) -> str: ...
    def status(self, run_id: str) -> str: ...  # queued|running|success|failed
```

Input is always a validated `JobSpec` (YAML, `version: 1`) — adapters never
parse YAML themselves. MVP ships the Airflow implementation (M1); a Dagster
adapter consumes the same specs unchanged.

`deploy` is validate-and-reconcile, not a file write: an invalid spec fails
validation before any orchestrator state changes, and the Airflow adapter
generates no DAG files — Airflow discovers one DAG per job from the mounted
`offtake.jobs.yml` at its next re-parse, so added or removed jobs reconcile
automatically.

### CI contract — `src/offtake/cli.py`

A stable CLI with documented exit codes (`0/1/2`). Concrete CI integrations
(GitHub Actions, Buildkite, GitLab) must be thin wrappers ≤ ~50 lines over
these commands — no CI-specific logic in Offtake itself.

### Warehouse targets — `src/offtake/profiles.py`

Targets are named output dicts rendered into `profiles.yml`, keyed by target
name. DuckDB is the default; `postgres`, `redshift`, `databricks`,
`bigquery`, and `snowflake` are env-selected server warehouses through this
seam (`OFFTAKE_WAREHOUSE_TYPE`), each verified by parse inside the built
runner image before shipping.

The dev target renders through this seam from `OFFTAKE_DEV_USER`: a
sanitized identifier → schema `dbt_<user>` and file
`<warehouse root>/dev/<user>.duckdb`. The renderer is the single
chokepoint — with a dev identity present it can only produce the dev
workspace, so the prod path is unreachable for dev-identified runs.

 ### Artifact store — `src/offtake/artifacts.py`

```
<root>/<project>/<env>/manifest.json     # state comparisons, docs (D7)
<root>/<project>/<env>/run_results.json  # run outcomes (D7)
<root>/runs/<dag_id>/<run_id>/…          # run snapshots: manifest.json,
                                         # run_results.json, freshness.json,
                                         # selection.json, logs/<task>/attempt=N.log
<root>/runs/ci/<run_id>/…                # CI staging: run.json + source.tar.gz
<root>/_ci/worker.json                   # CI worker heartbeat
<root>/approvals/<run_id>.json           # prod-apply approval records
<root>/control-plane/roles.json          # role assignments
<root>/control-plane/devices.json        # device grants
<root>/control-plane/credentials.json    # machine credentials (hashes only)
<root>/control-plane/audit/<seq>-<id>.json  # audit events (one object each)
```

The root also serves **control-plane operational state** — approval
records, CI staging, role assignments, device grants, machine credentials,
and audit events — read and written through `src/offtake/documents.py`, a
single scheme-dispatching helper (atomic temp-file + `os.replace` on a
filesystem root, one `put_object` on an `s3://` prefix). Two processes
configured with the same root observe each other's records with no shared
volume between them, restarted processes find their own state, and an
unreachable store fails **closed**: reads raise instead of reporting empty
state, and the API answers the standard `503 store_unavailable` envelope
rather than granting anything on a failed read.

`root` = `$OFFTAKE_ARTIFACTS_ROOT`: a filesystem path (bind-mount mode) **or**
an `s3://bucket/prefix` URI — the compose stack ships **RustFS** as the object
store and sets `airflow`, `runner`, **and** `ui-api` to `s3://offtake-artifacts`
(add-object-store-snapshots D4; ui-api serves run detail, lineage, freshness,
and catalog reads from the store — store connectivity failures surface as the
standard `503 store_unavailable` envelope). `<project>` keys on the
**dbt project name** (`dbt_project.yml`), so host and container paths agree.

The `runs/` prefix sits **beside** `<project>/<env>/`, never inside it, so a
runs retention rule can never expire a state baseline.

#### Run-snapshot retention

Retention is an ops-level lifecycle rule on the `runs/` prefix — scope every
rule to `runs/`, never to `<project>/<env>/` (that layout is state, not
history). Examples:

```bash
# AWS S3 lifecycle: expire objects under <prefix>/runs/ after 30 days
aws s3api put-bucket-lifecycle-configuration \
  --bucket offtake-artifacts \
  --lifecycle-configuration '{"Rules":[{"ID":"runs-30d","Status":"Enabled", \
    "Prefix":"<prefix>/runs/","Expiration":{"Days":30}}]}'
```

RustFS (compose) supports prefix lifecycle rules the same way through its S3
API — configure the equivalent `runs/` prefix rule on the `offtake-artifacts`
bucket. No rule is automated by offtake; the store owns retention.

**Migrating pre-cutover snapshots** (written to the `volumes/artifacts` bind
mount before this change): they are not served afterward (documented cutover,
design D5). Keep them with one bulk upload:

```bash
aws s3 cp volumes/artifacts/runs <root>/runs --recursive \
  --endpoint-url "${AWS_ENDPOINT_URL:-https://s3.amazonaws.com}"
```

Commands: `offtake artifacts ensure` (bucket bootstrap, idempotent),
`offtake artifacts push` (publish a run's artifacts — prod/deploy pipelines;
`--env` defaults to `prod`, or `dev-<user>` under an explicit
`OFFTAKE_DEV_USER`). A dev-identified `ci build` persists its own baseline
under `<project>/dev-<user>/` automatically; prod baselines are published by
the apply job's success-only post-step (flow 4). Reads happen automatically:
`ci build`/`ci run` fetch the prod manifest from the store; a missing object
degrades to a full build (warning), while store connectivity failures are
hard errors (exit 2). This layout is the foundation for slim CI today and
Cloud-migration importers later.

### Audit trail — `src/offtake/audit.py`

One append-only, tamper-evident event stream behind `audit.emit()`
(keyword-only; an invalid event or an unwritable store is logged and
dropped — an audit outage never masks a business outcome). Events validate
against the committed schema `src/offtake/schemas/audit-event.v1.json`
(closed shape, `v: 1`, catalog `action` enum) and chain sha256 hashes
(`prev_hash + "\n" + canonical JSON`) as **one JSON object per event**
under `control-plane/audit/` in the store root — the chain travels as data
(each event keeps its `seq` and `prev_hash`), so it survives a restart and
verifies identically on either backend. The trail is append-only: no API,
query parameter, or command updates or deletes an individual event;
retention prunes by age only.

Commands: `offtake audit verify` walks the chain read-only — exit `0`
intact, `1` tampered or truncated (each problem named on stderr), `2` when
the store is missing or unreadable (configuration error). Queries go
through `GET /api/audit` (admin-only; [ui.md](ui.md) route table), which
the server runs against the same bytes it writes.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `OFFTAKE_PROJECT_DIR` | `.` | CLI `--project` default |
| `OFFTAKE_TARGET` | — | CLI `--target` default |
| `OFFTAKE_PROFILES_DIR` | project dir | CLI `--profiles-dir` default |
| `OFFTAKE_STATE_DIR` | `<artifacts>/<dbt-project-name>/prod` | CLI `--state-dir` default |
| `OFFTAKE_DOCS_DIR` | — (compose `airflow`/`runner`: `/workspace/docs`) | directory `offtake docs build` publishes the freshly generated site to after a successful generate, replacing its contents; unset = generate only. Compose points it at the `./volumes/docs` mount the proxy serves at `/docs/` |
| `OFFTAKE_ARTIFACTS_ROOT` | `volumes/artifacts` (compose: `s3://offtake-artifacts` on `airflow`/`runner`/`ui-api`) | artifact store root — the store, a filesystem path **or** `s3://bucket/prefix`; snapshots (`runs/…`), D7 state (`<project>/<env>/…`), and control-plane operational state (`approvals/…`, `runs/ci/…`, `control-plane/…`) all live under it, and ui-api's snapshot/lineage/freshness/catalog reads resolve from it |
| `AWS_ENDPOINT_URL` | — | boto3 endpoint (compose sets `http://rustfs:9000`) |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | — | store credentials (compose defaults: `offtake` / `offtake-secret`) |
| `OFFTAKE_DUCKDB_PATH` | `offtake.duckdb` | sample project profile (its parent dir is the warehouse root for dev files) |
| `OFFTAKE_WAREHOUSE_TYPE` | `duckdb` | warehouse switch consumed by the sample profile **and** `profiles.py` (`warehouse-config`): `duckdb` keeps the file target; `postgres`/`redshift` target a server database via `OFFTAKE_DB_*` (redshift reuses the postgres connection contract); `databricks` targets a Databricks SQL warehouse (`host`/`catalog`/`token`/`http_path`); `bigquery` targets a BigQuery dataset (`method` fixed to `service-account`, `project`/`dataset`/`keyfile`); `snowflake` targets a Snowflake warehouse (`account`/`warehouse`/`database`/`user`/`password`/`role`); any other value fails before a build. The runner/airflow images set `DBT_ALLOW_EXPERIMENTAL_ADAPTERS=true` — dbt-oss gates its Postgres adapter behind that flag (databricks needs no gate) |
| `OFFTAKE_DB_HOST` / `OFFTAKE_DB_NAME` / `OFFTAKE_DB_USER` / `OFFTAKE_DB_PASSWORD` | — (required when the type is `postgres` or `redshift`; `HOST`/`NAME` also when it is `databricks`) | server-warehouse connection; a missing required one fails the render naming it (config error, exit 2) |
| `OFFTAKE_DB_TOKEN` / `OFFTAKE_DB_HTTP_PATH` | — (required only when the type is `databricks`) | Databricks PAT token + SQL warehouse path (`NAME` maps to the profile's `catalog`) |
| `OFFTAKE_DB_PROJECT` / `OFFTAKE_DB_DATASET` / `OFFTAKE_DB_KEYFILE` | — (all three required when the type is `bigquery`) | BigQuery GCP project, dataset, and service-account key path — the JSON is a mount, not a value: compose serves `./volumes/secrets` at `/workspace/secrets`, so point `OFFTAKE_DB_KEYFILE` inside the container |
| `OFFTAKE_DB_ACCOUNT` / `OFFTAKE_DB_WAREHOUSE` / `OFFTAKE_DB_ROLE` | — / — / — (`ACCOUNT` and `WAREHOUSE` required when the type is `snowflake`; `ROLE` optional) | Snowflake account + warehouse (`OFFTAKE_DB_NAME` is the database); `role` renders only when set |
| `OFFTAKE_DB_PORT` / `OFFTAKE_DB_SSLMODE` | `5432` / `prefer` | postgres/redshift connection defaults |
| `OFFTAKE_DEV_USER` | — | explicit developer identity: dev builds use schema `dbt_<user>` + file `<warehouse root>/dev/<user>.duckdb`; artifacts key as `dev-<user>`; also blocks `--target prod` for that run |
| `OFFTAKE_DEV_PATH` / `OFFTAKE_DEV_SCHEMA` | — | derived from `OFFTAKE_DEV_USER` by the CLI before dbt runs; read by the sample `profiles.yml` (`env_var` chain) |
| `OFFTAKE_JOB_RETRIES` | `1` | DAG task retries (alert fires on the final attempt only) |
| `OFFTAKE_APPLY_POOL_SLOTS` | `1` | slots for the `offtake_prod_apply` pool (compose sets it on the `airflow` service; `1` = one prod write at a time) |
| `OFFTAKE_DEVELOP_SLOTS` | `2` | concurrent develop-loop executions across all identities in `ui-api` — same-identity requests always serialize regardless of this value ([develop.md](develop.md)) |
| `OFFTAKE_SLACK_WEBHOOK_URL` | — | Slack alert webhook — [alerting.md](alerting.md); also read by `ui-api` for channel status and test sends |
| `OFFTAKE_ALERT_EMAIL` | — | alert email recipient (Airflow native SMTP; `ui-api` also uses it as the test send's recipient) |
| `AIRFLOW__SMTP__SMTP_HOST` / `AIRFLOW__SMTP__SMTP_PORT` / `AIRFLOW__SMTP__SMTP_USER` / `AIRFLOW__SMTP__SMTP_PASSWORD` / `AIRFLOW__SMTP__SMTP_MAIL_FROM` | — | Airflow's native SMTP, used for alert email and by `ui-api`'s notification test send |
| `AIRFLOW__SMTP__SMTP_STARTTLS` | `true` | `false` disables STARTTLS on `ui-api`'s notification test send (compose passes it to `ui-api` only) |
| `OFFTAKE_AIRFLOW_API_PASSWORD` | `offtake` | password of the fixed `offtake` API user, created at container start — **server-side only**: the ui-api → Airflow proxy credential over the compose network, never a client credential |
| `OFFTAKE_CREDENTIALS_FILE` | `<root>/control-plane/credentials.json` | machine-credential store (hashed `otk_…` entries) — an explicit path or `s3://` URI overrides the root-derived location; a pre-existing legacy file at the old default is copied into the store once at boot, only when the store key is absent |
| `OFFTAKE_AUDIT_DB` | `<root>/control-plane/audit/` | append-only audit store, one JSON object per event; an explicit path or `s3://` URI overrides the root-derived location, and an existing legacy SQLite file is migrated into the store once at boot (only while the store holds no events) |
| `OFFTAKE_AUDIT_RETENTION_DAYS` | unset (`0` = keep events indefinitely) | age-only audit retention: events older than N days are swept at server startup and every 24h and filtered from `GET /api/audit` reads; no parameter ever removes a specific event. An unparseable value keeps everything (fails safe) |
| `AIRFLOW_BASE_URL` | `http://localhost:8080/airflow` | orchestrator adapter's REST API base URL |

## Milestone status

| Milestone | State |
|---|---|
| M0 — dbt-oss + DuckDB container spike | ✅ validated — runner image builds (`dbt-oss` installs), `ci prepare` + `ci build` pass in-container: 2 models, 6 tests on DuckDB |
| M1 — job specs → Airflow DAG factory | 🟡 implemented by `add-scheduling-alerting` (AirflowAdapter + discovery DAG, unit-tested) — manual-trigger acceptance pending |
| M2 — compose stack boots end-to-end | 🟡 implemented (derived Airflow image + compose wiring; image builds) — stack boot acceptance pending |
| M3 — CI CLI contract | 🟡 scaffolded; unit-tested (mocked dbt) and exercised end-to-end in the runner container |
| M4 — docs integration + acceptance run | 🟡 implemented (install/architecture/alerting docs + post-run docs refresh) — acceptance run pending |

Verification commands (`uv run pytest`, `docker compose config -q`) are in
[AGENTS.md](https://github.com/allentv/offtake/blob/main/AGENTS.md).
