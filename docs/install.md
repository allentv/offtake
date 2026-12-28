# Installation

> **Pre-alpha.** The stack is scaffolded but milestones M0–M2 (validate the
> `dbt-oss` runner, boot the compose stack end-to-end) have not run yet.
> Expect rough edges; report them as issues.

## Prerequisites

- Docker + Docker Compose v2
- For local CLI/development: Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/)
  (or any Python package manager), plus `dbt-oss` on your PATH for `offtake ci *`
  outside the container

## Run the stack

```bash
git clone https://github.com/allentv/offtake.git
cd offtake
docker compose up -d
```

| Surface | URL |
|---|---|
| Airflow UI (schedules, run history) | http://localhost:8080/airflow |
| Docs site | http://localhost:8080/docs/ |
| RustFS console (object store) | http://localhost:9001 (S3 API: localhost:9000) |

First boot initializes Airflow's metadata database (the `airflow-db` service)
and can take a minute. Logs: `docker compose logs -f airflow`.

Tear down: `docker compose down` (add `-v` to also drop the Airflow metadata
volume).

## Object store (RustFS)

The stack ships an S3-compatible RustFS instance as the artifact store
(`s3://offtake-artifacts`). Bootstrap it once per fresh volume:

```bash
docker compose --profile tools run --rm rustfs-init   # runs `offtake artifacts ensure`
```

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
| `OFFTAKE_ARTIFACTS_ROOT` | `volumes/artifacts` | artifact store root: path or `s3://bucket/prefix` |
| `OFFTAKE_DUCKDB_PATH` | `offtake.duckdb` | DuckDB file location (sample profile) |
| `AWS_ENDPOINT_URL` + `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` | — | S3 store endpoint/credentials (set in compose for RustFS) |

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
- [job-spec.md](job-spec.md) — the job spec format
- [../MVP-SCOPE.md](../MVP-SCOPE.md) — what is and isn't in the MVP
