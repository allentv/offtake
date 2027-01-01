# Offtake

[![CI](https://github.com/allentv/offtake/actions/workflows/ci.yml/badge.svg)](https://github.com/allentv/offtake/actions/workflows/ci.yml)
[![docs](https://github.com/allentv/offtake/actions/workflows/docs.yml/badge.svg)](https://github.com/allentv/offtake/actions/workflows/docs.yml)
[![License](https://img.shields.io/github/license/allentv/offtake)](https://github.com/allentv/offtake/blob/main/LICENSE)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/allentv/offtake/badge)](https://securityscorecards.dev/viewer/?uri=github.com/allentv/offtake)

**A self-hosted, open-source alternative to dbt Cloud.**

Keep your dbt project, artifacts, and data inside your own infrastructure:
Airflow-orchestrated dbt jobs, a pluggable CI contract, generated docs and
lineage, and persisted state artifacts for slim CI — packaged as a single
`docker compose up`.

> **Status: pre-alpha.** Contracts and interfaces are defined
> ([MVP-SCOPE.md](MVP-SCOPE.md)); **M0 is validated** — the dbt-oss runner
> image builds and runs the sample project against DuckDB (2 models, 6 tests).
> **M1 (Airflow adapter + DAG factory), M2 stack wiring, and M4 docs refresh
> are implemented** (change `add-scheduling-alerting`): unit-tested, the
> derived Airflow image builds — but end-to-end stack acceptance has not run
> yet. M3 (CI contract) is scaffolded and exercised. Do not use in
> production.

## Why Offtake

dbt Cloud teams that want out pay for the *platform around dbt* — scheduling,
run history, CI, docs hosting — not the engine, which is free. Offtake
rebuilds that platform layer on open components:

| dbt Cloud provides | Offtake |
|---|---|
| Job scheduler + run history | [Apache Airflow](https://airflow.apache.org/) behind an orchestrator adapter |
| Job failure alerts | Slack webhook + Airflow SMTP email ([docs/alerting.md](docs/alerting.md)) |
| CI with state comparison | CI-agnostic CLI contract (`offtake ci *`) — bring GitHub Actions, Buildkite, anything |
| Docs + lineage | `dbt docs` output served statically, refreshed on every run |
| Hosted state (`dbt State`) | Per-environment artifacts on your own disk (`manifest.json`, `run_results.json`) |
| Deployments to prod | Queued **prod apply** — one `apply: true` job, single-slot pool, state-aware build, last writer wins ([docs/job-spec.md](docs/job-spec.md)) |
| Warehouse compute | **Your** warehouse — DuckDB by default; Postgres and Databricks opt-in (`OFFTAKE_WAREHOUSE_TYPE`) |

Non-goals for the MVP (auth, multi-tenancy, Snowflake targets, Semantic
Layer) are listed in [MVP-SCOPE.md](MVP-SCOPE.md) §4.

Coming from dbt Cloud? The runbook
**[docs/migrate-from-dbcloud.md](docs/migrate-from-dbcloud.md)** imports
your jobs, seeds prod state, and gates decommissioning on a passing
state-comparison build.

## Quickstart

```bash
git clone https://github.com/allentv/offtake.git && cd offtake
mise install && (cd web && pnpm install && pnpm build)  # control-plane UI bundle
docker compose up -d
docker compose --profile tools run --rm rustfs-init   # one-time: artifact bucket
# Control UI:  http://localhost:8080/          (docs/ui.md)
# Airflow UI:  http://localhost:8080/airflow
# Docs site:   http://localhost:8080/docs/
# RustFS UI:   http://localhost:9001  (S3 API on :9000)
```

From any CI system (or your shell):

```bash
offtake ci prepare --project examples/sample_project   # deps + parse  → exit 2 on config/parse errors
offtake ci build   --project examples/sample_project   # state-based build → exit 1 on test failure
offtake docs build --project examples/sample_project   # regenerate docs site
```

On pull requests, one command replicates the dbt Cloud CI job — lint,
state-based build into an ephemeral `offtake_ci_<pr>` schema, cleanup on
merge ([docs/ci.md](docs/ci.md)):

```bash
offtake ci run    --project examples/sample_project --pr 42
offtake ci cleanup --project examples/sample_project --pr 42
```

Full instructions: **[docs/install.md](docs/install.md)**.

## Architecture

```mermaid
flowchart TB
    subgraph CI["Any CI system"]
        P["offtake ci prepare / build / docs build"]
    end
    DEV["Developer"] --> PROXY
    P --> PROXY
    subgraph Stack["docker compose (your infrastructure)"]
        PROXY["Caddy — one entrypoint"]
        AF["Airflow<br/>scheduler + run history<br/>dbt runs in-container"]
        RUN["runner image<br/>dbt-oss + DuckDB<br/>CI + manual runs"]
        DOCS["static docs site"]
        OBJ[("RustFS S3<br/>artifacts/<br/>&lt;project&gt;/&lt;env&gt;/")]
    end
    PROXY --> AF
    PROXY --> DOCS
    RUN --> OBJ
    RUN -.-> DOCS
```

Detailed design, data flows, and interface contracts:
**[docs/architecture.md](docs/architecture.md)**.

## Repository layout

```
src/offtake/            CLI package (the CI contract + job spec + adapter interface)
web/                    control-plane UI (Vite + React; see docs/ui.md)
docker-compose.yml      MVP stack: proxy, ui-api, Airflow + metadata db, dbt runner
runner/                 dbt runner image (dbt-oss)
examples/sample_project/  working dbt project + offtake.jobs.yml
pipelines/reference-ci.sh CI-agnostic reference pipeline
.githooks/             pre-commit hook — runs lint + tests + type check before each commit
.woodpecker.yml         Woodpecker CI: lint + tests + type check + compose/Caddy validation + image build
docs/www/              docs site (VitePress): `mise run docs`, built by .github/workflows/docs.yml
docs/                   install · architecture · alerting · authentication · job-spec · ui
openspec/               spec-driven change workflow (specs + changes)
.agents/skills/         AgentSkills for AI coding agents (incl. OpenSpec workflows)
```

## For AI agents

See **[AGENTS.md](AGENTS.md)** — commands, layout, contracts, and the OpenSpec
workflow to follow. This repo is OpenSpec-initialized (`openspec list --json`
for status); planning artifacts live in `openspec/changes/`, current behavior
in `openspec/specs/`.

## Design decisions (summary)

1. **`dbt-oss` only** — Apache 2.0 throughout; no proprietary `dbt` code, no
   PLA obligations.
2. **Airflow is the default orchestrator**, behind an adapter interface so a
   Dagster adapter can be added without touching job definitions.
3. **CI is pluggable by contract, not integration** — one CLI, thin wrappers
   per CI.
4. **DuckDB as the MVP target** — zero credentials, deterministic runs;
   warehouse adapters arrive through the profiles seam.
5. **Postgres warehouse support is deferred** (dbt-labs/dbt#13123) — an
   explicitly accepted risk.

Full table with rationale: [MVP-SCOPE.md](MVP-SCOPE.md) §2.

## Naming

"Offtake" after an *offtake channel* — the structure that diverts water from a
river onto your own land. Not affiliated with dbt Labs; dbt is a trademark of
Fivetran/dbt Labs. This project builds on [`dbt-oss`](https://github.com/dbt-labs/dbt)
(Apache 2.0).

## License

[Apache 2.0](LICENSE) — chosen to match the `dbt-oss` license, so the whole
distribution carries a single licensing story.
