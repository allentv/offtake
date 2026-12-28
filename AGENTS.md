# AGENTS.md — guidance for AI coding agents

Guidance for agents working on this repository. Humans: see [README.md](README.md)
and [MVP-SCOPE.md](MVP-SCOPE.md).

## What this is

**Offtake** — a self-hosted, open-source (Apache 2.0) alternative to dbt Cloud:
Airflow-orchestrated dbt jobs, a pluggable CI contract, generated docs, and
persisted state artifacts, packaged as a docker compose stack. Current status:
**M0 validated** (the dbt-oss runner image builds and runs the sample project
against DuckDB end-to-end); **milestones M1–M4 of
[MVP-SCOPE.md](MVP-SCOPE.md) are not yet executed.** Do not claim features
work that are only scaffolded.

## Commands

```bash
uv sync --group dev          # set up venv (pytest, pyyaml)
uv run pytest                # the whole test suite — must pass, runs in seconds
uv run offtake --help        # CLI smoke check
uv run offtake ci prepare --project examples/sample_project   # needs dbt-oss installed
docker compose config -q     # validates the compose file without starting anything
openspec list --json         # OpenSpec status — run this first for any OpenSpec work
```

There is no separate lint/typecheck pipeline yet; `uv run pytest` is the gate.
Never run full docker stacks or install dbt inside the dev venv just to test —
tests mock the dbt subprocess.

## Layout

```
src/offtake/            the CLI package
  cli.py                 `offtake ci prepare|build|run|cleanup`, `offtake docs build` (CI contract;
                         `run`/`cleanup` replicate the dbt Cloud CI job — docs/ci.md),
                         `offtake artifacts ensure|push` (RustFS/S3 store — docs/architecture.md)
  jobspec.py             job spec YAML schema v1 + validation
  artifacts.py           per-environment artifact paths (contract D7)
  profiles.py            profiles.yml rendering (DuckDB target today)
  orchestrators/         OrchestratorAdapter protocol (§6.1); Airflow impl is M1
.woodpecker.yml           CI: pytest, compose config, Caddyfile validate, image build
docker-compose.yml       MVP stack: proxy, airflow + metadata db, runner
runner/                  dbt runner image (dbt-oss)
config/caddy/            single-entrypoint proxy (Caddyfile)
examples/sample_project/ dbt sample project + offtake.jobs.yml
pipelines/reference-ci.sh CI-agnostic reference pipeline
docs/                    install, architecture, job-spec
openspec/                specs (current behavior) and changes (planned work)
.agents/skills/          AgentSkills-format skills (OpenSpec workflows)
```

## Contracts — do not break silently

- **CLI exit codes**: `0` pass · `1` dbt test/build failure · `2`
  configuration/parse error (including missing dbt binary). Callers: CI
  pipelines and (future) orchestrator DAGs.
- **Job spec `version: 1`** is the adapter contract; bump only with a
  migration note in `docs/job-spec.md` and spec updates via OpenSpec.
- **Artifact layout** `<root>/<project>/<env>/manifest.json` (D7) underpins
  state comparisons — CI and adapters both depend on it.
- **Licensing**: this repo is Apache 2.0, matching `dbt-oss`. Never add code
  from the proprietary `dbt` distribution (PLA). Postgres warehouse support is
  explicitly out of scope for the MVP (accepted risk, D6).

## Conventions

- Python ≥ 3.11, stdlib-first; the only runtime dep is PyYAML.
- Tests live in `tests/`, deterministic, no network, no docker, no dbt binary.
- Docs live in `docs/`; deep-scope decisions live in `MVP-SCOPE.md` — update
  them in the same change as the behavior they describe.
- One idea per document; don't duplicate content between README, docs/, and
  MVP-SCOPE — link instead.

## OpenSpec workflow

This project is OpenSpec-initialized (schema `spec-driven`). For any request
involving planned behavior changes:

1. Run `openspec list --json` first (read the JSON even if it exits non-zero).
2. Follow the skill in `.agents/skills/` that matches the task
   (`openspec-propose` for new plans, `openspec-apply-change` to implement,
   `openspec-sync-specs`/`openspec-archive-change` to finish).
3. `openspec/specs/` describes current behavior; `openspec/changes/<name>/`
   holds one planned change. Never edit specs directly to smuggle in a change.
