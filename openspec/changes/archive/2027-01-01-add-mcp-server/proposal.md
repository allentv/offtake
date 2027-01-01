# Proposal

## Why

AI agents are becoming first-class users of data platforms, and Offtake
already exposes its whole read surface as a JSON API — but no agent can
call it without hand-rolled HTTP glue. MCP is the protocol agents
speak natively; the ratified direction is an MCP facade that lets agents
query runs, lineage, catalog, and freshness through the standard
protocol while every answer still comes from existing contracts.

## What Changes

- **New MCP server, read-only first**: a v1 tool surface of ten tools —
  `list_runs`, `get_run`, `get_run_results`, `get_blast_radius`,
  `get_lineage`, `get_catalog`, `get_freshness`, `list_jobs`, `doctor`
  — where each tool maps 1:1 to an existing `ui-api` endpoint (mapping
  table per `docs/ui.md`; see Impact for the exact endpoints). Output is
  the endpoint's JSON, passed through unmodified.
- **Two transports, one tool surface**: stdio (local agent processes)
  and streamable-HTTP (remote, org-wide access). Both expose the same
  tools, schemas, and outputs.
- **Authorization is borrowed, not owned**: the HTTP transport requires
  a bearer machine credential carrying the `agent:read` scope (defined
  by `add-machine-credentials`), with effective permission further
  constrained by the requester's role (defined by `add-rbac`). The MCP
  layer stores no credentials, issues no tokens, and defines no roles.
- **Errors surface the uniform envelope**: upstream
  `{"error": {"code", "message"}}` failures become MCP tool errors
  carrying the same code and message — no MCP-specific error taxonomy.
- **Facade-stability rule (spec-level requirement)**: the MCP layer may
  not introduce behavior not expressible in the underlying contracts;
  MCP spec-version upgrades touch only the facade layer.
- **v2 write tools, specified but gated**: `trigger_ci`, `rerun`, and
  `approve_apply` are recorded as a clearly sequenced v2 section that
  is not implementable in v1 — each requires `add-rbac`,
  `add-prod-apply-approval`, and `add-audit-log` to land first.

## Capabilities

### New Capabilities

- `agent-access` — the MCP facade: tool surface, transports,
  authorization delegation, error mapping, and facade stability. Owns
  the v1 read-only contract and the gated v2 write-tool boundary.

### Modified Capabilities

- none. `run-monitoring`, `data-lineage`, `data-catalog`,
  `data-freshness`, `orchestration`, and `prod-apply` describe behavior
  behind the facade and are unchanged — the MCP layer only calls them.

## Impact

- **Contract mapping (build the table from `docs/ui.md`; every v1 tool
  is an existing endpoint):**
  - `list_runs` → `GET /api/runs[?job=name]`
  - `get_run` → `GET /api/runs/{run_id}`
  - `get_run_results` → `GET /api/runs/{run_id}/results`
  - `get_blast_radius` → `GET /api/runs/{run_id}/blast-radius`
  - `get_lineage` → `GET /api/lineage`
  - `get_catalog` → `GET /api/catalog`
  - `get_freshness` → `GET /api/freshness`
  - `list_jobs` → `GET /api/jobs`
  - `doctor` → `GET /api/health`
  - v2 (gated): `trigger_ci` → `POST /api/jobs/{name}/run`,
    `rerun` → `POST /api/runs/{run_id}/rerun`, `approve_apply` → the
    approval endpoint introduced by `add-prod-apply-approval`.
- **Finding, not scope**: `src/offtake/cli.py` has no `--format json`
  option on any subcommand (and no `doctor` command), so there is no
  JSON-emitting CLI command for the facade to wrap. v1 tools therefore
  back onto `ui-api` endpoints only; adding JSON output to the CLI is a
  separate concern this change does not take on.
- **New code**: an MCP module in `src/offtake/` plus tests. The
  transport serves beside `ui-api` (`docker-compose.yml` shows where a
  service would run; wiring a compose service is a note only, not
  implemented here).
- **Dependencies on in-flight changes**: `add-machine-credentials`
  (scope `agent:read` for v1, `agent:write` for v2) and `add-rbac`
  (role resolution, fresh per request). Coexists with `add-login`
  sessions: browsers use session cookies, agents use bearer machine
  credentials.
- **Out of scope**: MCP resources and prompts, docs-site embedding,
  server-side agent memory/state, any business logic or storage in the
  MCP layer, write tools in v1, offline/air-gap behavior (never spec'd).