# Installation

> **Pre-alpha.** M0 (the `dbt-oss` runner spike) is validated and the stack's
> scheduling/alerting features are implemented, but the compose stack has not
> yet been booted end-to-end (acceptance pending). Expect rough edges; report
> them as issues.

## Prerequisites

- Docker + Docker Compose v2
- For local CLI/development: Python ≥ 3.15 and [uv](https://docs.astral.sh/uv/)
  (or any Python package manager), plus `dbt-oss` on your PATH for `offtake ci *`
  outside the container
- For the local CLI proxy and `offtake doctor`: a running stack and a
  browser to approve device login ([dev-proxy.md](dev-proxy.md))

## Run the stack

```bash
git clone https://github.com/allentv/offtake.git
cd offtake
mise install && (cd web && pnpm install && pnpm build)  # control-plane UI bundle
docker compose up -d
```

| Surface | URL |
|---|---|
| Control-plane UI (jobs, runs, freshness) | http://localhost:8080/ ([ui.md](ui.md)) |
| Airflow UI (schedules, run history) | http://localhost:8080/airflow |
| Docs site | http://localhost:8080/docs/ |
| RustFS console (object store) | http://localhost:9001 (S3 API: localhost:9000) |

First boot initializes Airflow's metadata database (the `airflow-db` service)
and can take a minute. Logs: `docker compose logs -f airflow`.

Sign in to the control plane with the documented local-dev account
**`offtake` / `offtake`** (compose default, verifier-only — override it
before exposing the stack; both methods and every variable in
[authentication.md](authentication.md)).

Tear down: `docker compose down` (add `-v` to also drop the Airflow metadata
volume).

## Object store (RustFS)

The stack ships an S3-compatible RustFS instance as the artifact store
(`s3://offtake-artifacts`). Bootstrap is automatic: `docker compose up -d`
runs `offtake artifacts ensure` as a one-shot (`rustfs-init`, retried
while rustfs comes up) and starts `ui-api` only after the bucket exists —
re-run it by hand with `docker compose run --rm rustfs-init` if you ever
point the stack at a fresh volume on its own.

Credentials default to `offtake` / `offtake-secret`; override with
`OFFTAKE_RUSTFS_ACCESS_KEY` / `OFFTAKE_RUSTFS_SECRET_KEY` before `up`.
To publish artifacts from the host CLI, point boto3 at it:

```bash
export AWS_ENDPOINT_URL=http://localhost:9000
export AWS_ACCESS_KEY_ID=offtake AWS_SECRET_ACCESS_KEY=offtake-secret
export OFFTAKE_ARTIFACTS_ROOT=s3://offtake-artifacts
offtake artifacts push --project examples/sample_project
```

To fall back to bind-mount mode, set `OFFTAKE_ARTIFACTS_ROOT` to a path.

## Use the runner (dbt execution)

The runner service is intentionally not started as a daemon — invoke it on
demand:

```bash
docker compose run --rm runner ci prepare --project /workspace/project
docker compose run --rm runner ci build   --project /workspace/project
docker compose run --rm runner docs build --project /workspace/project
```

The sample project, artifacts, and DuckDB file are bind-mounted; the compose
file sets `OFFTAKE_DUCKDB_PATH=/workspace/warehouse/offtake.duckdb`.
`docs build` also publishes through the mount: compose sets
`OFFTAKE_DOCS_DIR=/workspace/docs` (the `./volumes/docs` bind mount), so a
successful run copies the fresh site straight to what the proxy serves at
`http://localhost:8080/docs/` — no manual copy step.

## Local development

```bash
uv sync --group dev     # venv with pytest + pyyaml
uv run pytest           # test suite (seconds; no network/docker/dbt needed)
uv run offtake --help   # CLI smoke check
docker compose config -q  # compose syntax validation without starting
```

CI reference pipeline (any CI can run it unchanged):

```bash
pipelines/reference-ci.sh
```

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `OFFTAKE_PROJECT_DIR` | `.` | dbt project directory for the CLI |
| `OFFTAKE_TARGET` | — | dbt target within the profile |
| `OFFTAKE_PROFILES_DIR` | project directory | where `profiles.yml` lives |
| `OFFTAKE_STATE_DIR` | `<artifacts-root>/<dbt-project-name>/prod` | where the prod `manifest.json` lives |
| `OFFTAKE_DOCS_DIR` | — (compose `airflow`/`runner`: `/workspace/docs`) | directory `offtake docs build` publishes the freshly generated site to after a successful generate (replacing its contents); unset = generate only |
| `OFFTAKE_ARTIFACTS_ROOT` | `volumes/artifacts` | artifact store root (path or `s3://bucket/prefix`): dbt artifacts, snapshots, and control-plane operational state (`control-plane/` keys) |
| `OFFTAKE_DUCKDB_PATH` | `offtake.duckdb` | DuckDB file location (sample profile) |
| `OFFTAKE_WAREHOUSE_TYPE` | `duckdb` | warehouse switch (sample profile + renderer): `duckdb` file target, or a `postgres`/`redshift`/`databricks`/`bigquery`/`snowflake` server warehouse; any other value fails before a build ([architecture.md](architecture.md#environment-variables)) |
| `OFFTAKE_DB_HOST` / `OFFTAKE_DB_NAME` / `OFFTAKE_DB_USER` / `OFFTAKE_DB_PASSWORD` | — (required when the type is `postgres` or `redshift`; `HOST`/`NAME` also when it is `databricks`) | server-warehouse connection; a missing required variable fails the render naming it (config error, exit 2) |
| `OFFTAKE_DB_TOKEN` / `OFFTAKE_DB_HTTP_PATH` | — (required only when the type is `databricks`) | Databricks PAT token + SQL warehouse path (`NAME` maps to the profile's `catalog`) |
| `OFFTAKE_DB_PROJECT` / `OFFTAKE_DB_DATASET` / `OFFTAKE_DB_KEYFILE` | — (all three required when the type is `bigquery`) | BigQuery project, dataset, and service-account key path: drop the JSON at `./volumes/secrets/<name>.json` (compose mounts the directory `:ro` at `/workspace/secrets`) and set `OFFTAKE_DB_KEYFILE=/workspace/secrets/<name>.json` |
| `OFFTAKE_DB_ACCOUNT` / `OFFTAKE_DB_WAREHOUSE` / `OFFTAKE_DB_ROLE` | — / — / — (`ACCOUNT` + `WAREHOUSE` required when the type is `snowflake`; `ROLE` optional) | Snowflake account + warehouse (`OFFTAKE_DB_NAME` is the database); `role` renders only when set |
| `OFFTAKE_DB_PORT` / `OFFTAKE_DB_SSLMODE` | `5432` / `prefer` | postgres/redshift connection defaults |
| `AWS_ENDPOINT_URL` + `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` | — | S3 store endpoint/credentials (set in compose for RustFS) |
| `OFFTAKE_JOB_RETRIES` | `1` | retries per DAG task; the failure alert fires only on the final attempt |
| `OFFTAKE_SLACK_WEBHOOK_URL` | — | Slack webhook receiving run failure/warning alerts ([alerting.md](alerting.md)) |
| `OFFTAKE_ALERT_EMAIL` | — | recipient address for alert emails sent via Airflow's native SMTP ([alerting.md](alerting.md)) |
| `AIRFLOW__SMTP__SMTP_HOST` | — | SMTP server Airflow uses to send alert emails |
| `AIRFLOW__SMTP__SMTP_PORT` | — | SMTP port |
| `AIRFLOW__SMTP__SMTP_USER` | — | SMTP username |
| `AIRFLOW__SMTP__SMTP_PASSWORD` | — | SMTP password |
| `AIRFLOW__SMTP__SMTP_MAIL_FROM` | — | From address for Airflow-sent email |
| `AIRFLOW__SMTP__SMTP_STARTTLS` | `true` | set `false` to skip STARTTLS on the notification test send's SMTP connection ([alerting.md](alerting.md)) |
| `OFFTAKE_ALERTS_ENABLED` | `true` | kill switch for the in-process control-plane alert evaluator — `false` means no control-plane alerts and no evaluator logging ([alerting.md](alerting.md#control-plane-alerts)) |
| `OFFTAKE_ALERT_INTERVAL_SECONDS` | `60` | control-plane alert evaluation interval ([alerting.md](alerting.md#control-plane-alerts)) |
| `OFFTAKE_ALERT_SUSTAINED_EVALS` | `3` | consecutive failing evaluations before a control-plane gauge signal (readiness, approval age) fires |
| `OFFTAKE_ALERT_BURST_COUNT` | `5` | counter events within one interval that fire a control-plane alert immediately, bypassing the window |
| `OFFTAKE_ALERT_APPROVAL_AGE_SECONDS` | `3600` | age the oldest pending approval may reach before the approval-age signal starts failing |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | _(unset)_ | enables OTLP trace export to this collector endpoint ([opentelemetry.md](opentelemetry.md)) |
| `OTEL_TRACES_SAMPLER` | `parentbased_always_on` | standard sampler selection ([opentelemetry.md](opentelemetry.md#defaults-this-repo-ships)) |
| `OTEL_TRACES_SAMPLER_ARG` | — | sampler argument, e.g. the ratio for `traceidratio` |
| `OTEL_BSP_SCHEDULE_DELAY` | `5000` | trace export interval in milliseconds |
| `OTEL_BSP_MAX_QUEUE_SIZE` | `2048` | bounded span queue; overflow is dropped, never blocking |
| `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` | `512` | spans per export batch (must not exceed the queue) |
| `OFFTAKE_AIRFLOW_API_PASSWORD` | `offtake` | password of the fixed `offtake` Airflow REST API user (created at container start) — **server-side only**: the ui-api → Airflow proxy credential; never a client credential |
| `OFFTAKE_CREDENTIALS_FILE` | `<root>/control-plane/credentials.json` | machine-credential store — derived from the store root (path or `s3://` prefix); set the variable to an explicit path or `s3://` URI to override |
| `OFFTAKE_AUTH_USERS` | — (compose defaults to the `offtake`/`offtake` dev verifier) | verifier lines for local password accounts, `user:pbkdf2_sha256$…` — never plaintext ([authentication.md](authentication.md)) |
| `OFFTAKE_USERS_FILE` | — | file of the same verifier lines, merged with `OFFTAKE_AUTH_USERS` |
| `OFFTAKE_SESSION_TTL` | `86400` | session lifetime in seconds |
| `OFFTAKE_OIDC_ISSUER` / `OFFTAKE_OIDC_CLIENT_ID` | — | OIDC issuer and client id; both set enables single sign-on |
| `OFFTAKE_OIDC_CLIENT_SECRET` | — | OIDC client secret, when the provider issues one |
| `OFFTAKE_OIDC_SCOPES` | `openid profile email` | OIDC scopes |
| `OFFTAKE_OIDC_REDIRECT_URI` | `http://localhost:8081/api/auth/oidc/callback` | registered OIDC callback; behind the proxy use `https://<host>/api/auth/oidc/callback` |
| `AIRFLOW_BASE_URL` | `http://localhost:8080/airflow` | Airflow REST API base URL used by the orchestrator adapter |
| `OFFTAKE_DBT_VERSION` | `2.0.15` (compose) | dbt version pin served by `GET /api/version` — what `offtake doctor` compares local dbt against (runner/airflow images pin `dbt-oss==2.0.15`) |
| `OFFTAKE_ENDPOINT` | — | stack endpoint for stack-backed subcommands: `--endpoint` > this > a running `offtake dev up` proxy > none ([dev-proxy.md](dev-proxy.md)) |
| `OFFTAKE_DEVELOP_SLOTS` | `2` | concurrent develop-loop executions across all identities — same-identity requests always serialize, whatever this is ([develop.md](develop.md)) |
| `OFFTAKE_UPSTREAM` | `http://localhost:8080` | upstream base URL the `offtake dev up` proxy forwards to |
| `OFFTAKE_PROXY_SOCKET` | `<dev state dir>/proxy.sock` | proxy socket location — an absolute path wins, relative values are ignored ([dev-proxy.md](dev-proxy.md)) |
| `OFFTAKE_DEV_STATE_DIR` | `~/.local/state/offtake/dev` | local device state (0700): keypair `device.json` + `identity.json` — identity only, never tokens or roles ([dev-proxy.md](dev-proxy.md)) |
| `OFFTAKE_DEVICES_FILE` | `<root>/control-plane/devices.json` | server-side device grant store — derived from the store root; an explicit path or `s3://` URI overrides |

Alert channels and their behavior (including the unset case) are described in
[alerting.md](alerting.md); login methods, the dev default and session
behavior in [authentication.md](authentication.md).

## Data on disk

Everything the stack persists is under `volumes/` (gitignored):

```
volumes/warehouse/                   DuckDB database file
volumes/docs/                        generated docs site
rustfs-data (docker volume)          S3 object store: artifacts bucket
```

Back up `volumes/` **and** the `rustfs-data` volume and you back up Offtake's
entire state.

## Next

- [architecture.md](architecture.md) — components, flows, contracts
- [dev-proxy.md](dev-proxy.md) — device login, the local proxy, and `offtake doctor`
- [alerting.md](alerting.md) — failure alerting behavior
- [job-spec.md](job-spec.md) — the job spec format
- [MVP-SCOPE.md](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md) — what is and isn't in the MVP
