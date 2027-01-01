# Design

## Context

`offtake docs build` (`cmd_docs_build`, `src/offtake/cli_commands.py`) runs
`dbt docs generate`, which writes the site into `<project>/target/` and
restores `run_results.json` around it. The proxy serves `./volumes/docs` at
`/docs/` (`config/caddy/Caddyfile`, mount `docker-compose.yml:13`). Nothing
copies between the two directories — verified during the 2027-01-01 §8
acceptance run: `docs_refresh` succeeded, `volumes/docs/` stayed empty,
`/docs/` 404'd; a container-side copy made it 200. Neither the `airflow` nor
the `runner` service even mounts `volumes/docs`. Constraints that shape the
approach:

- the Caddyfile route must stay byte-identical (archived
  `add-control-plane-ui` acceptance note); the documented contract for the
  served directory is `volumes/docs/` (`docs/ui.md`, `docs/install.md`,
  `docs/kubernetes.md` — the k8s proxy image `COPY`ies it at build time);
- containers run as root; Docker creates a fresh checkout's `volumes/*`
  root-owned, so a host-side writer can be denied (observed);
- exit-code contract: 0 pass · 1 dbt failure · 2 configuration error.

See proposal.md for motivation.

## Goals / Non-Goals

**Goals:**

- After any successful `docs_refresh`-opted-in run on the compose stack,
  `/docs/` serves the just-generated site with no manual copy.
- Publish failures are loud and contract-shaped (exit 2, actionable message),
  never silent success.
- Zero change to the Caddyfile, job-spec schema, artifact layout (D7), and
  the `offtake docs build` command line itself.

**Non-Goals:**

- Runtime docs refresh in the k8s deployment (image-baked snapshot stays as
  is; see Risks).
- Docs-site content itself (column lineage via `--static-analysis strict`,
  catalog polish).
- DAG lifecycle issues found alongside the acceptance run (paused-by-default
  DAGs, orphaned runs) — separate changes.

## Decisions

**D1 — Publish inside `cmd_docs_build`, gated by `OFFTAKE_DOCS_DIR`.**
After a successful generate, copy `<project>/target/*` into the directory named
by `OFFTAKE_DOCS_DIR`; when the variable is unset, behave exactly as today.
*Alternatives:* (a) a separate `offtake docs publish` subcommand chained into
the DAG's bash command — rejected: new CLI surface, an extra link that can be
forgotten, and `docs/architecture.md` already promises the run's refresh
updates the served site; (b) mounting `<project>/target` into the proxy and
serving it directly — rejected: breaks the documented `volumes/docs`
contract, the k8s image build, and requires a Caddyfile change the archived
acceptance note pins.

**D2 — Compose wires the variable, not the code.** `airflow` and `runner`
get `OFFTAKE_DOCS_DIR=/workspace/docs` plus a `./volumes/docs:/workspace/docs`
mount; the proxy's existing `:ro` mount is untouched. The DAG task command
(`offtake docs build …`) is unchanged — env alone flips the behavior, so the
same code path serves DAG runs, `docker compose run runner docs build`, and
any host invocation that opts in.

**D3 — Replace, don't merge.** Clearing the destination before copying keeps
stale hashed assets and removed pages from lingering. *Alternative:* merge
without clearing — rejected: dead links to old asset hashes.

**D4 — Publish only on rc 0; publish failure → exit 2.** A generate failure
must not touch the served site (spec scenario "No refresh on failure"), and a
publish failure is an environment/configuration fault — the same class as the
documented missing-state errors — reported with the offending directory
named. *Alternative:* warn and exit 0 — rejected: silently never publishing
is the exact bug being fixed.

**D5 — No atomic swap.** The destination is a mount-point root, so
temp-dir + rename swap is unavailable without changing the mount layout
(rejected: symlink indirection breaks the k8s `COPY` and adds moving parts).
The non-atomic window is a local single-host copy measured in milliseconds.

## Risks / Trade-offs

- [Non-atomic replace → a concurrent visitor can see a partial site] →
  accepted at MVP scale; revisit with staged copy + swap only if the window
  is ever observed.
- [A failed publish now fails the `docs_refresh` task (and, after retries,
  the run)] → intended: loud failure is the fix; alerting already fires on
  failed runs.
- [Host-side `docs build` with `OFFTAKE_DOCS_DIR` set on a fresh clone hits
  the root-owned `volumes/docs` and exits 2] → message names the directory
  and the fix; the compose path (containers run as root) is unaffected and
  remains the documented flow.
- [k8s proxy image serves the `volumes/docs` snapshot captured at image
  build; a running cluster's docs go stale until rebuild] → out of scope
  here; documented in this design as the follow-up (mount a shared docs
  volume with the publisher in the chart, or rebuild on publish).

## Migration Plan

Deploy is `docker compose up -d --build`: `cmd_docs_build` ships inside the
`airflow`/`runner` images (repo-root context copies `src/`), so both images
rebuild, then the next `docs_refresh` run populates `volumes/docs/`. No data
migration; existing `volumes/docs` contents are replaced on first publish.
Rollback = revert the change and rebuild; unsetting `OFFTAKE_DOCS_DIR` alone
restores the old no-publish behavior at runtime.
