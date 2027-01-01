# The MCP server — agent access to the control plane

Offtake ships a Model Context Protocol server: a **read-only** facade whose
nine tools map 1:1 onto existing `ui-api` endpoints and return each
endpoint's JSON unmodified. Agents call tools; nothing behind the facade is
duplicated — authorization, error envelopes, and payloads all come from the
same contracts the UI uses. Endpoint reference: [ui.md](ui.md); machine
credentials: [ci.md](ci.md); roles and effective permissions:
[authorization.md](authorization.md).

## The nine v1 tools

| Tool | Endpoint |
|---|---|
| `list_runs` | `GET /api/runs[?job=name]` |
| `get_run` | `GET /api/runs/{run_id}` |
| `get_run_results` | `GET /api/runs/{run_id}/results` |
| `get_blast_radius` | `GET /api/runs/{run_id}/blast-radius` |
| `get_lineage` | `GET /api/lineage` |
| `get_catalog` | `GET /api/catalog` |
| `get_freshness` | `GET /api/freshness` |
| `list_jobs` | `GET /api/jobs` |
| `doctor` | `GET /api/health` |

Each tool's `inputSchema` is a committed JSON Schema file in this repo and
is also the enforced schema: `get_run`, `get_run_results`, and
`get_blast_radius` require `run_id`; `list_runs`' `job` is optional (mirroring
the optional `?job=` query). A successful result is the endpoint's payload,
field for field; a failed one is an MCP tool error whose text carries the
response `status` plus the endpoint's own `{"error": {"code", "message"}}`
envelope verbatim — the facade invents no error codes. Arguments that fail
the committed schema fail uniformly too, as a 400 `invalid_request` envelope.

## Authorization

Every tool call — on either transport — needs a machine credential whose
scopes include `agent:read` **and** a subject whose current role holds
`read` (roles resolve fresh on every call, so a role change lands on the
next request with no re-authentication):

- **streamable-HTTP**: send `Authorization: Bearer <token>` on every request.
- **stdio**: export the token in the launch environment as `OFFTAKE_TOKEN` —
  the same variable the CI contract uses ([ci.md](ci.md)).

The MCP layer stores no credentials and issues nothing: validity is judged
by the machine-credential store, permission by the role store. A missing,
malformed, invalid, or revoked credential is a 401 `unauthorized` tool
error; a credential without `agent:read`, or a subject without the role, is
403 `insufficient_scope` — in both cases before any endpoint is consulted.

Issue a token (the token prints once):

```bash
export OFFTAKE_TOKEN=$(offtake credentials issue \
  --name agent --scope agent:read --subject agent)
```

The subject must hold a role (viewer or above) or every call is denied —
see [authorization.md](authorization.md).

## Running it

### stdio (local agents)

```bash
export OFFTAKE_PROJECT_DIR=examples/sample_project
export OFFTAKE_TOKEN=otk_…        # from `offtake credentials issue` above
uv run python -m offtake.mcp      # --transport stdio is the default
```

The server speaks line-delimited JSON-RPC on stdin/stdout — configure the
agent to launch that command and inherit the token from its environment.
Smoke check from any MCP client: `initialize` → `tools/list` →
`tools/call` `doctor` → `{"status": "ok"}`.

### streamable-HTTP (remote agents)

```bash
export OFFTAKE_PROJECT_DIR=examples/sample_project
uv run python -m offtake.mcp --transport http --host 0.0.0.0 --port 8082
```

The endpoint is `http://localhost:8082/mcp`; responses are plain JSON (no
SSE framing), and clients authenticate with the bearer header above. For
org-wide access a `mcp` service would run beside `ui-api` in
`docker-compose.yml` — same project/artifact environment, exposed through
Caddy like `/api/*` — but compose wiring is deliberately not part of this
change.

## Finding: the CLI has no JSON output

`src/offtake/cli.py` has no `--format json` option on any subcommand and no
`doctor` command, so there is no JSON-emitting CLI surface for a facade to
wrap: every v1 tool maps to a `ui-api` endpoint only. Adding JSON output to
the CLI is a separate concern this change does not take on.

## Deferred: the v2 write tools are gated

v1 is read-only. `trigger_ci`, `rerun`, and `approve_apply` are specified
but **not registered**: `tools/list` on a v1 server contains exactly the
nine read tools above. A follow-up v2 change registers them only with all
three prerequisite changes in place — `add-rbac` (role constraint per
request), `add-prod-apply-approval` (the approval endpoint
`approve_apply` maps to), and `add-audit-log` (one audit entry per
invocation) — each requiring scope `agent:write` constrained by the
caller's role. Until that change lands, the three write tools stay out of
every server.
