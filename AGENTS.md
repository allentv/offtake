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
mise install                 # provision pinned python/uv/node (optional — uv-only still works)
mise run setup               # = uv sync --group dev && git config core.hooksPath .githooks (enables the hook)
mise run check               # THE full gate: uv run ruff check && uv run pytest -q -n 4 --dist loadfile && uv run pyrefly check
git config core.hooksPath .githooks   # enable the pre-commit gate hook (manual one-liner; setup does it)
uv sync --group dev          # set up venv (pytest, pyyaml, pyrefly, hypothesis, ruff)
uv run ruff check            # lint — ruff is THE linter (line-length 120); 0 errors, per-site `# noqa` only
uv run pytest -q -n 4 --dist loadfile   # the whole test suite (example + property tests) — must pass, runs in seconds
uv run pyrefly check         # static type check — pyrefly is THE type checker; 0 errors, no mypy/pyright
uv run offtake --help        # CLI smoke check
uv run offtake ci prepare --project examples/sample_project   # needs dbt-oss installed
docker compose config -q     # validates the compose file without starting anything
mise run docs                # docs site with live reload (VitePress, docs/www)
mise run docs-build          # docs gate — dead links fail the build
openspec list --json         # OpenSpec status — run this first for any OpenSpec work
```

The gate is `uv run ruff check`, then `uv run pytest -q -n 4 --dist
loadfile`, then `uv run pyrefly check` — what `mise run check` runs and
what the CI `test` step in `.woodpecker.yml` runs (as separate steps,
always the full suite); the tracked `.githooks/pre-commit` hook runs the
same gate on every local commit, with pytest and pyrefly concurrent
there (sequential on the other surfaces — see
openspec/changes/parallelize-gate-checks design D2), but its pytest
stage runs only tests related to the staged + unstaged + untracked
changes (selected by `.githooks/related-tests.sh`, with a fail-safe
fallback to the full suite — openspec/changes/scope-precommit-tests).
Lint and type check always run at full scope in the hook, and
`mise run check`/CI always run the full suite. The hook is enabled per clone by
`git config core.hooksPath .githooks` (`mise run setup` does it);
`git commit --no-verify` is the only documented bypass — CI runs the gate
on push regardless. Suppressions are inline and per-site only:
`# pyrefly: ignore[<rule>]` on the exact line (today: the three `airflow`
imports, a package intentionally absent from the dev venv) and
`# noqa: <rule>` for ruff (today: the deliberate blind except in
`alerts.py`); never lower error severities, disable rules, or exclude
paths in `pyproject.toml`.
Never run full docker stacks or install dbt inside the dev venv just to test —
tests mock the dbt subprocess.

## Layout

```
src/offtake/            the CLI + control-plane package
  cli.py                 argparse facade + `main` for the CLI contract; command groups live in
                         sibling `cli_*.py` modules (core/transport/ci/commands/credentials/parser):
                         `offtake ci prepare|build|run|cleanup`, `offtake docs build` (CI contract;
                         `run`/`cleanup` replicate the dbt Cloud CI job — docs/ci.md),
                         `offtake artifacts ensure|push` (RustFS/S3 store — docs/architecture.md)
  webapi/                control-plane HTTP package: `route_request` (pure dispatch) in routes.py,
                         handlers in auth/runs/reads/ci/admin/payloads, server.py + __main__
                         (`python -m offtake.webapi`); monkeypatch seams live in the module that
                         calls them (runs: find_run/list_runs/AirflowAdapter, auth: credential
                         store, ci: CI_SOURCE_MAX_BYTES)
  jobspec.py             job spec YAML schema v1 + validation
  audit.py               append-only audit trail: `emit` seam, object-per-event store
                         (`audit_store.py`, one JSON object per event under the store root),
                         `offtake audit verify`
  schemas/               committed JSON Schemas (external-wire contracts; audit-event.v1.json)
  artifacts.py           per-environment artifact paths (contract D7)
  auth.py                sessions, password accounts, attempt throttle (login)
  oidc.py                OIDC sign-in: discovery, PKCE, token exchange (login)
  profiles.py            profiles.yml rendering (DuckDB target today)
  orchestrators/         OrchestratorAdapter protocol (§6.1); Airflow impl in `airflow.py`
                         facade + `airflow_api|commands|tasks.py` siblings (M1)
.githooks/                pre-commit hook — runs the local gate (pytest scoped to related tests) before each commit
.woodpecker.yml           CI: ruff + pytest + pyrefly, compose config, Caddyfile validate, image build
.github/workflows/docs.yml  docs gate on every PR + VitePress build published to GitHub Pages on main
docs/www/                 docs site project (VitePress; markdown sources stay in docs/*.md, config in docs/www/.vitepress/)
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

- Python ≥ 3.15 with a **closed approved runtime-dependency list** —
  stdlib-first was retired by `adopt-fastapi-stack` (2026-12-31); a
  package outside the list needs a flagged amendment in the change that
  needs it, the way every earlier addition was. The list: PyYAML,
  boto3 (S3 artifact store), PyJWT with its `[crypto]` extra
  (`cryptography`) — OIDC ID-token signature verification (`add-login`
  D4) and device keypairs/request signing (`add-dev-proxy`, D2) —
  jsonschema (audit-event validation at emission, `add-audit-log` 1.1),
  fastapi, uvicorn, pydantic, fastmcp — the control-plane HTTP
  stack and MCP server (`adopt-fastapi-stack`, which also pins their
  versions in `pyproject.toml`) — and opentelemetry-sdk with
  opentelemetry-exporter-otlp-proto-http — OTLP trace export from the
  control plane (`add-grafana-opentelemetry-integration` D3, which pins
  their versions in `pyproject.toml` and records the new transitives
  `protobuf` and `requests`).
- Frontend (`web/`): follow
  [.agents/skills/react-conventions/SKILL.md](.agents/skills/react-conventions/SKILL.md)
  for React/TypeScript work. The repo also vendors UI skills under
  `.agents/skills/`: `impeccable` (visual design/UX polish) and the Vercel
  React set (`vercel-react-best-practices`, `vercel-composition-patterns`,
  `web-design-guidelines`) — load them for design and React-performance work.
- Tests live in `tests/`, deterministic, no network, no docker, no dbt binary.
- **500-line file budget**: no source file over 500 lines — `tests/`, `src/`,
  `dags/`, and `web/src` alike, enforced by `tests/test_file_lengths.py`
  (it rides `uv run pytest`, so the gate and CI both catch it). Split
  oversized files into cohesive modules *before* crossing the budget; never
  raise the limit or exclude paths to make a check pass.
- Docs live in `docs/` and are published as a static site (VitePress project
  in `docs/www/`, nav/sidebar in `docs/www/.vitepress/config.ts`); every doc
  must build under `mise run docs-build` — dead links fail the build.
  Deep-scope decisions live in `MVP-SCOPE.md` — update docs in the same
  change as the behavior they describe.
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
