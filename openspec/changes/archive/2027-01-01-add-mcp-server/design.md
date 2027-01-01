# Design

## Context

`src/offtake/webapi/` is the FastAPI control-plane package (ported by
`adopt-fastapi-stack`, 2026-12-31) whose test seam is
`route_request(method, target)` — a pure function returning
`(status, payload)` with the uniform `{"error": {"code", "message"}}`
envelope, already covering every read endpoint the MCP tools need
(`docs/ui.md` holds the table). The CLI (`src/offtake/cli.py`) has **no**
`--format json` on any subcommand and no `doctor` command, so there is
no JSON-emitting CLI surface to wrap — recorded as a finding, not scope;
all v1 tools back onto the `ui-api` contracts. There is no MCP concept
in the codebase today: bearer machine credentials with
`agent:read`/`agent:write` scope come from `add-machine-credentials`,
roles (viewer/developer/admin, resolved fresh per request) from
`add-rbac`, sessions for browsers from `add-login` — all three landed.
The project rule is a **closed approved runtime-dependency list**
(`adopt-fastapi-stack` retired stdlib-first; the list now includes
fastapi, uvicorn, pydantic, and fastmcp — `add-login` had amended it for
PyJWT), and the encoding policy is: JSON on the wire, committed JSON
Schema for external-wire boundaries, `typing.Protocol` in process.
Compose runs `ui-api` (`python -m offtake.webapi`) beside Caddy's proxy
on 8081 — that is where an HTTP MCP service would sit (note only; this
change adds no compose/Caddy wiring). See proposal.md for motivation.

## Goals / Non-Goals

**Goals:**

- One tool registry shared by both transports, so surface parity holds
  by construction.
- Every tool handler is a call to an existing contract plus verbatim
  pass-through of its payload — nothing else in the facade.
- Authorization verdicts come exclusively from the machine-credential
  and RBAC contracts; the facade only enforces them.

**Non-Goals:**

- MCP resources/prompts, docs-site embedding, agent memory/state.
- Write tools (v2), compose/Caddy wiring, JSON output for the CLI.
- Any storage, token issuance, or role definition in the facade.

## Decisions

**D1 — One MCP server, two thin transport adapters.** One FastMCP
server (D5) implements `initialize`, `tools/list`, and `tools/call`
against one tool registry; its stdio transport (line-delimited JSON-RPC
over stdin/stdout) and its streamable-HTTP transport (plain-JSON
responses — our tools never need SSE streaming) are selected by a flag
on our `python -m offtake.mcp` entry point, which adds only tool
registration and the D3 authorization seam. *Alternative:* two separate
servers — tool-surface parity would then be convention, not structure;
rejected.

**D2 — Data reads call `route_request` in-process; the facade does not
proxy through ui-api's HTTP guard.** Each handler translates tool
arguments into a `route_request` call (the exact contract ui-api serves)
and passes the payload through; non-2xx `(status, envelope)` becomes a
tool error carrying that envelope verbatim. *Alternative:* forward
`GET`/`POST` over HTTP to a running ui-api — rejected: it would depend
on how ui-api's session guard (`add-login`) treats machine bearers
(settled between those two changes, not by this facade), adds a network
hop for identical bytes, and `route_request` is already the tested single
source of endpoint behavior. The stdio adapter does not wrap the CLI
either — the CLI has no JSON output (finding recorded in the proposal).

**D3 — Authorization is enforced at the transport, decided by the shared
contracts.** Streamable-HTTP requires `Authorization: Bearer <cred>`;
the facade validates it by invoking the machine-credential contract's
validation seam (`add-machine-credentials`) and resolves the caller's
roles fresh on every request through `add-rbac`, then enforces the
verdict (401/403 envelope surfaced as a tool error). The facade stores
no credentials, defines no roles, and issues nothing — it holds identity,
decides nothing. The stdio adapter presents the same bearer (provided in
its launch environment) through the same validation path, so local and
remote agents share one authorization story. *Alternative:* ride
ui-api's `/api/*` session guard — wrong model (cookies are for
browsers; `add-login` explicitly leaves headless CI to machine
credentials) and it would entangle the facade with another change's
in-flight seam.

**D4 — Input schemas are committed JSON Schema files, loaded at
startup.** Per the encoding policy, each v1 tool's `inputSchema` lives as
a committed JSON Schema document alongside the MCP module; the server
adverts it verbatim and a test asserts the advertised schema equals the
file. MCP protocol messages are JSON-RPC 2.0 (JSON — no protobuf; no
second-implementation trigger exists).

**D5 — Build on FastMCP; no hand-rolled protocol layer** (amended
2026-12-31 by `adopt-fastapi-stack`, which superseded the original
hand-roll decision). The `fastmcp` package — in the closed approved
dependency list and pinned in `pyproject.toml` — provides
`initialize`, `notifications/initialized`, `ping`, `tools/list`,
`tools/call`, and both transports, so this change implements tools and
the D3 authorization seam only, never JSON-RPC framing, handshake
state, or transport plumbing. The original decision's sole rationale
was the stdlib-first rule; that rule is retired, so the cost the
hand-roll avoided no longer exists, and the ecosystem implementation
carries protocol conformance as a maintained property. The official
MCP Python SDK stays **test-only**: the conformance integration test
(task 5.1) drives the FastMCP server with the official SDK client
through both transports. Spec upgrades ride the pinned `fastmcp`
version, keeping the facade-stability requirement ("upgrades touch only
the facade") true by dependency pin rather than by re-implementation.

**D6 — v2 write tools are a later change, not a flag.** The registry is
plain data; v1 ships no `trigger_ci`/`rerun`/`approve_apply` handlers,
so there is no dormant code path to accidentally expose. The gated v2
section (spec) records the mapping and preconditions for the follow-up
change that lands after `add-rbac`, `add-prod-apply-approval`, and
`add-audit-log`.

**D7 — Deployment note.** For org-wide HTTP access a `mcp` service would
run beside `ui-api` in `docker-compose.yml`: same runner image,
`python -m offtake.mcp --transport http`, same
`OFFTAKE_PROJECT_DIR`/artifacts envs, exposed through Caddy like
`/api/*`. This change specifies the server only; wiring is explicitly not
implemented here.

## Risks / Trade-offs

- [FastMCP version drift or transport quirks (e.g. an SSE-shaped HTTP
  response where our tools expect plain JSON)] → the package is pinned
  in `pyproject.toml`; the official-SDK conformance test drives both
  transports end-to-end on every upgrade and asserts the plain-JSON
  response shape rather than assuming it, and upgrades stay confined to
  the facade layer per the spec's facade-stability requirement.
- [Machine-credentials/RBAC land after the facade] → the facade depends
  only on their contracts; integration is one seam (validate + resolve),
  verified by tests written against the contract shapes recorded in the
  proposal/spec. Integration tasks are sequenced after those changes.
- [ui-api's session guard and machine bearers interact for `/api/*`] →
  does not affect the facade: MCP never rides `/api/*`; it enforces
  bearer credentials itself via the shared contracts (D3).
- [Facade accretes logic during future tool additions] → the spec's
  no-behavior-of-its-own requirement plus a review rule: a handler is
  argument translation, one contract call, and pass-through — anything
  else belongs in the contract it would duplicate.
- [stdio agents must hold a credential] → correct by design (identity
  travels with the caller); the credential is read from the launch
  environment, never logged, never stored by the facade.

## Migration Plan

Fully additive: a new module and entry point; no existing endpoint,
CLI contract, or spec changes (proposal's Capabilities confirm this).
Deploy = run the new command; rollback = stop running it. No compose
wiring in this change, so the running stack is untouched.

## Open Questions

- The concrete callable shape of `add-machine-credentials`' validation
  seam (function vs. protocol) — answerable when that sibling change
  lands; it changes neither the specs, the approach, nor the task
  breakdown (task verification is contract-level: invalid credential →
  401 envelope as tool error).