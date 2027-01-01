# Proposal

## Why

The MVP-SCOPE §8 acceptance run (2027-01-01) failed step 3: `/docs/` returns
404 on a fresh stack. `offtake docs build` generates the dbt docs site into
`<project>/target/`, but no code path ever copies it to `volumes/docs/` — the
directory the proxy serves at `/docs/` — so the `orchestration` spec's
docs-refresh requirement ("the docs site is regenerated") is not met in the
served, user-visible sense, and `docs/architecture.md` documents behavior that
does not exist. This is the one hard failure of the acceptance script and the
first thing an invited tester hits.

## What Changes

- `offtake docs build` publishes the freshly generated site to a configured
  docs directory after a **successful** generation, replacing stale content so
  the served site matches the project state; publication is skipped when no
  directory is configured.
- The compose stack configures the `airflow` and `runner` services with the
  docs-directory environment variable and a `./volumes/docs` mount, so DAG
  `docs_refresh` tasks and manual `docker compose run runner docs build`
  invocations publish to the location the proxy serves.
- Failures keep the documented exit-code contract: publish failure is an
  actionable configuration error (exit 2), dbt failure stays exit 1, success 0.
- Documentation (`docs/architecture.md`, `docs/install.md`, `docs/ui.md`) is
  aligned with the now-true publish behavior.
- No job-spec, artifact-layout (D7), or CLI command-surface changes; the
  quickstart commands stay identical.

## Capabilities

### New Capabilities

(none — the behavior extends an existing requirement rather than introducing
a new system boundary)

### Modified Capabilities

- `orchestration`: the requirement **Successful runs can refresh the docs
  site** gains an explicit publication guarantee — the regenerated site must
  become the site the stack serves at `/docs/`, including on a fresh stack's
  first opted-in run — plus scenarios pinning the served-content and
  no-publish-on-failure outcomes.

## Impact

- **Code**: `src/offtake/cli_commands.py` (`cmd_docs_build` publish step);
  `docker-compose.yml` (env + volume mounts for `airflow` and `runner`);
  tests for the publish step under `tests/`.
- **Docs**: `docs/architecture.md` §flows, `docs/install.md`, `docs/ui.md`
  route note — claims become verified behavior.
- **Not affected**: job spec v1, artifact store layout, CI exit-code
  contract, Caddyfile route (byte-identical), control-plane UI.
- **Known follow-up (out of scope)**: the k8s proxy image bakes
  `volumes/docs` at build time (`docs/kubernetes.md`), so a running cluster's
  docs snapshot refreshes only on image rebuild — recorded in design.md, not
  changed here.
