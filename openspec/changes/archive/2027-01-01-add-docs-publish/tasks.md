# Tasks

## 1. Publish step in `offtake docs build`

- [x] 1.1 Implement the `OFFTAKE_DOCS_DIR` publish in `cmd_docs_build`
      (`src/offtake/cli_commands.py`): skip when unset; publish only after a
      successful generate; replace the destination's contents; a publish
      failure prints an actionable message naming the directory and exits 2,
      and a dbt failure still exits 1 without touching the destination —
      verify with new unit tests covering all four cases (unset no-op,
      success replaces stale files, publish failure → exit 2, dbt failure →
      no publish) and `uv run pytest` passing
- [x] 1.2 Document `OFFTAKE_DOCS_DIR` in the environment-variable tables in
      `docs/architecture.md` and `docs/install.md`, and align the docs-flow
      wording in `docs/architecture.md` (flow 5) with the publish behavior —
      verify with `mise run docs-build` passing (dead links fail the build)

## 2. Compose wiring

- [x] 2.1 Add `OFFTAKE_DOCS_DIR=/workspace/docs` and the
      `./volumes/docs:/workspace/docs` mount to both the `airflow` and
      `runner` services in `docker-compose.yml` (proxy mount untouched) —
      verify with `docker compose config -q` and
      `docker compose config | grep -c OFFTAKE_DOCS_DIR` showing both
      services
- [x] 2.2 Add the `OFFTAKE_DOCS_DIR` row to the `docs/install.md`
      environment table and note in the runner section that `docs build`
      publishes through the mount — verify with `mise run docs-build`
      passing

## 3. End-to-end verification

- [x] 3.1 Run the full gate `mise run check` (ruff + pytest + pyrefly) and
      confirm it exits 0 after the change
- [x] 3.2 Re-run the §8.3 acceptance path on a fresh stack: clear
      `volumes/docs`, `docker compose up -d --build`, run the documented
      `rustfs-init` bootstrap, trigger the `nightly` job, then verify
      `curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/docs/`
      returns 200 and the served page is the dbt docs site for the sample
      project (models/lineage/tests present) with no manual copy step

## Workflow follow-up

- Run `openspec validate --specs` and resolve any findings.
- Review the change, then archive it with `openspec archive add-docs-publish --yes`
  once implementation lands, per the project workflow.
