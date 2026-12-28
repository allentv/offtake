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

First boot initializes Airflow's metadata database (the `airflow-db` service)
and can take a minute. Logs: `docker compose logs -f airflow`.

Tear down: `docker compose down` (add `-v` to also drop the Airflow metadata
volume).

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
| `OFFTAKE_STATE_DIR` | `<artifacts-root>/<project>/prod` | where the prod `manifest.json` lives |
| `OFFTAKE_ARTIFACTS_ROOT` | `volumes/artifacts` | artifact store root |
| `OFFTAKE_DUCKDB_PATH` | `offtake.duckdb` | DuckDB file location (sample profile) |

## Data on disk

Everything the stack persists is under `volumes/` (gitignored):

```
volumes/artifacts/<project>/<env>/   manifest.json, run_results.json (contract D7)
volumes/warehouse/                   DuckDB database file
volumes/docs/                        generated docs site
```

Back up `volumes/` and you back up Offtake's entire state.

## Next

- [architecture.md](architecture.md) — components, flows, contracts
- [job-spec.md](job-spec.md) — the job spec format
- [../MVP-SCOPE.md](../MVP-SCOPE.md) — what is and isn't in the MVP
