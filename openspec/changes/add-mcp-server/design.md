# Design

## Context

`src/offtake/webapi.py` is a stdlib `ThreadingHTTPServer` whose core is
`route_request(method, target)` — a pure function returning
`(status, payload)` with the uniform `{"error": {"code", "message"}}`
envelope, already covering every read endpoint the MCP tools need
(`docs/ui.md` holds the table). The CLI (`src/offtake/cli.py`) has **no**
`--format json` on any subcommand and no `doctor` command, so there is
no JSON-emitting CLI surface to wrap — recorded as a finding, not scope;
all v1 tools back onto the `ui-api` contracts. There is no MCP,
credential, or role concept in the codebase today: bearer machine
credentials with `agent:read`/`agent:write` scope come from the in-flight
`add-machine-credentials`, roles (viewer/developer/admin, resolved fresh
per request) from the in-flight `add-rbac`, sessions for browsers from
the in-flight `add-login`. The project rule is stdlib-first (runtime deps
being deliberately minimal — `add-login` amends it only for PyJWT), and
the encoding policy is: JSON on the wire, committed JSON Schema for
external-wire boundaries, `typing.Protocol` in process. Compose runs
`ui-api` (`python -m offtake.webapi`) beside Caddy's proxy on 8081 —
that is where an HTTP MCP service would sit (note only; this change adds
no compose/Caddy wiring). See proposal.md for motivation.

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

**D1 — One MCP core, two thin transport adapters.** A single session
core implements `initialize`, `tools/list`, and `tools/call` against one
tool registry; a stdio adapter (line-delimited JSON-RPC over
stdin/stdout) and a streamable-HTTP adapter (JSON-RPC 2.0 `POST` on one
endpoint, plain-JSON responses — our tools never need SSE streaming)
wrap it. Invoked as `python -m offtake.mcp` with a transport flag.
*Alternative:* two separate servers — tool-surface parity would then be
convention, not structure; rejected.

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

**D5 — Hand-roll the minimal, version-pinned MCP subset; official SDK is
test-only.** Needed methods are `initialize`, `notifications/initialized`,
`ping`, `tools/list`, `tools/call`. The official `mcp` Python SDK pulls
pydantic/httpx/anyio into a deliberately stdlib-first project, so the
server side is hand-written against a pinned MCP spec version (same
pattern as the hand-rolled webapi and OIDC core). The SDK appears only
as a dev-dependency driving an integration test through both transports —
conformance is proven against the ecosystem implementation, not our
reading of the spec. Spec upgrades touch only the facade (spec
requirement), so this stays bounded.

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

- [Hand-rolled MCP subset drifts from the protocol] → pin one spec
  version, integration-test both transports with the official SDK client,
  and lean on the spec's facade-stability requirement so upgrades are
  confined to this layer.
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