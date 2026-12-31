# Design

## Context

`src/offtake/webapi/` is a stdlib `ThreadingHTTPServer` split (2026-12-31)
into `routes.py` (string dispatch in `_route`), `payloads.py` (hand-rolled
envelope helpers + body parsing), `auth.py` (bearer → device → session
guard order, `declared_permission` fail-closed mapping), and `server.py`
(`python -m offtake.webapi` — the compose entrypoint). Its core seam is
`route_request(method, target, …) → (status, payload)`: a pure, socketless
call path that ~25 `test_webapi_*` files and the rbac property tests walk.
Ten-plus specs pin the observable behavior the port must not change
(uniform `{error:{code,message}}` envelopes, guard order, 401/403/405/503
mappings). Caddy forwards `/api/*` to ui-api on 8081; `/docs/` is already
the dbt docs site. The stdlib-first rule lives only in `AGENTS.md` (no spec
pins it). `add-mcp-server` (in-progress) designed a hand-rolled MCP subset
(D5) under that rule; the owner has now decided to adopt FastAPI, Pydantic,
and FastMCP (2026-12-31). See proposal.md for motivation.

## Goals / Non-Goals

**Goals:**

- Byte-identical client behavior across the port: same routes, payloads,
  envelope codes, guard order, and fail-closed defaults — proven by the
  existing suite plus a characterization matrix captured *before* the port.
- Hermetic, socketless tests preserved (in-process ASGI), including the
  rbac route-walk property test.
- OpenAPI document + interactive page served per the `api-docs` spec,
  truthful for every routed endpoint (request *and* response shapes).
- `python -m offtake.webapi`, compose, and Caddy wiring unchanged.

**Non-Goals:**

- Changing any endpoint's contract, adding/removing routes, or API
  versioning.
- Rewriting the CLI, worker, orchestrators, or other stdlib modules —
  this change ports the HTTP control plane and sets the policy; other
  surfaces adopt incrementally later.
- Implementing the MCP server (only the stack decision; `add-mcp-server`
  applies later with its design amended).
- Async-ifying the Airflow proxy/dbt calls (they stay blocking, single
  uvicorn worker — same process model as today).

## Decisions

**D1 — Port inside the existing package; `routes.py` + `server.py` are
the swap point.** The package split already isolated the framework-free
handler functions: `payloads.py` becomes Pydantic models + envelope
helpers, `routes.py` becomes FastAPI routers (one router per existing
module), `auth.py` becomes a dependency chain, `server.py` becomes a
programmatic uvicorn launcher. Handlers keep their logic; only the
parsing/dispatch/validation shell changes. *Alternative:* greenfield
FastAPI app — rejected: re-derives routing from scratch against 23 specs
with no diff advantage.

**D2 — One ordered auth dependency, not composable middleware.** Guard
order (bearer present ⇒ never falls back to session; device signature on
a guarded route ⇒ verify-or-401 with no cookie fallback; else session ⇒
401; then permission ⇒ 403) is reproduced as a single dependency with the
same explicit branch sequence as today's `route_request`, returning the
same `rbac.Identity`. Exempt paths (`PUBLIC_PATHS`, `/api/auth/*`) are
per-route exemptions, exactly as now. Permissions attach per-route as a
required permission; **undeclared ⇒ admin** stays the router-level
default, and the machine-readable route table (method, path, permission)
remains one structure so the rbac property test keeps walking the real
surface. *Alternative:* layered `Depends` chain — rejected: each layer
risking fall-through to the next is precisely the bearer→session
regression class the current order exists to prevent.

**D3 — Envelope parity via exception handlers, gated by a characterization
matrix.** `ApiError` maps to a FastAPI exception handler emitting
`{error:{code,message}}`; `RequestValidationError`, 404, and 405 defaults
are overridden to the existing codes (`invalid_request`/`not_found`/
`method_not_allowed`, …) — pydantic's `{"detail": […]}` shape must never
reach a client (invariant test). Before any handler moves, a
characterization test records route × failure-mode → (status, envelope)
against the **current** implementation; the port must replay it
byte-identically. That matrix plus the ten-plus envelope-pinning specs is
the acceptance contract. The malformed-request-target fallback (fail-closed
raw-path classification) is kept at the app edge and pinned by its own
regression test.

**D4 — Response models are in scope; the document must be truthful.**
The `api-docs` spec requires response shapes for every routed endpoint,
so each handler family gains a Pydantic response model (shared
`ErrorEnvelope` plus per-family models mirroring today's payloads);
handlers return validated models. Request bodies get Pydantic models
replacing `_json_body` hand-parsing. The docs page is served from local
assets — no CDN fetches (self-hosted/offline posture). *Alternative:*
dict-only responses with free-form `responses={…}` schemas — rejected:
aspirational docs are the drift this change exists to end.

**D5 — Deployment stays exactly as wired.** `python -m offtake.webapi`
runs uvicorn programmatically on 8081, one worker (process-local state
such as the credential-store cache and audit sweep keeps today's
single-process assumptions), sync handlers; compose/Caddy untouched.
`/api/openapi.json` and `/api/docs` ride the existing `@api` proxy rule —
no proxy change (a spec scenario pins this).

**D6 — Policy amendment is explicit and closed-list.** `AGENTS.md`
stdlib-first is rewritten to a closed approved runtime list: existing
deps plus `fastapi`, `uvicorn`, `pydantic`, `fastmcp` (pinned in
`pyproject.toml`, shipped in `runner/Dockerfile`). *Alternative:*
"no rule" — rejected: the repo's norm is a curated list with flagged
amendments; this keeps that discipline.

**D7 — FastMCP supersedes `add-mcp-server` D5; that change is amended,
not duplicated.** Its `agent-access` delta is implementation-agnostic and
untouched; before `add-mcp-server` applies, its design D5 is rewritten
(via the update-change workflow) to build on FastMCP with this change as
its dependency. Nothing MCP ships here.

**D8 — `route_request(method, target, **seams)` survives as the stable
test facade, reimplemented over in-process ASGI.** The facade keeps its
exact signature (seams: `mount`, `identity`, `store`, `headers`,
`workload_fetcher`, …) and now dispatches through the FastAPI app via
an in-process ASGI transport, mapping seams to dependency
overrides/app-state. The ~25 `test_webapi_*` files, the rbac property
walk, and the characterization matrix from D3 therefore keep their call
sites and assertions byte-identical across the cutover — only the code
under the facade changes. The `monkeypatch.setattr(webapi.<module>, …)`
handler seams keep working unchanged because handler modules still own
those globals. *Alternative:* rewrite the suite onto
`TestClient`/`dependency_overrides` idioms — rejected: it rewrites ~400
tests in the same change that swaps the framework, doubling the
regression surface for zero client-visible gain; the facade can retire
in a later cleanup if the idiomatic style is ever preferred.

## Risks / Trade-offs

- [Envelope drift during the port] → characterization matrix captured
  first; spec-by-spec sweep over the ten-plus envelope-pinning specs;
  invariant test forbids any non-envelope error body.
- [Guard-order regression (silent session fallback)] → auth tests run
  unchanged before/after; single ordered dependency (D2); explicit tests
  for bearer-present and device-present fall-through-forbidden cases.
- [URL normalization differences (uvicorn/h11 vs the raw-path fallback)]
  → protocol-level regression test with a malformed request-target;
  preserve fail-closed classification or fail loudly at the edge.
- [OpenAPI response models bloat the diff] → accepted: it is the
  spec'd deliverable; models mirror existing payloads 1:1 (no redesign).
- [Image size and dependency surface grow] → accepted by the policy
  amendment; pins keep builds reproducible.
- [Two in-flight changes (`add-mcp-server`) reference the old stack] →
  D7 sequencing: its design is amended before it applies; both changes
  record the dependency.
- [Sync handlers block the single worker under load] → same capacity as
  today's threading server for current traffic; async conversion is a
  later, measured decision.

## Migration Plan

Single-release, stateless cutover: land this change (deps + port +
docs surface) in one merge behind the existing entrypoint; rollback =
revert the merge (no data, no schema, no protocol migration). Deploy
order: this change → amend `add-mcp-server` design D5 → implement MCP on
FastMCP. The gate (`mise run check`) plus the characterization matrix and
spec sweep must be green at merge.

## Open Questions

- Exact pinned versions (fastapi/pydantic/fastmcp/uvicorn minors) —
  chosen at apply time against current stable; recorded in `pyproject.toml`
  and the image, does not affect specs or task shape.
- Whether the interactive docs page needs a spec'd route-table deep link
  from the SPA later — deferred; the `api-docs` spec covers the HTTP
  surface only.
