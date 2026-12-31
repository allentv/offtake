# Proposal

## Why

The stdlib-first rule in `AGENTS.md` (runtime deps deliberately limited to
PyYAML, boto3, PyJWT, jsonschema) has shaped the control-plane API into a
hand-rolled ~2,100-line HTTP stack: a `ThreadingHTTPServer` with a
string-matching dispatcher, hand-written body validation, and a
hand-maintained endpoint table in `docs/ui.md` that can drift from
behavior. The owner has decided (2026-12-31) to revisit the rule and
adopt the ecosystem-standard stack — **FastAPI + Pydantic + FastMCP** —
which brings declarative request validation, generated OpenAPI
documentation, and an idiomatic MCP server implementation instead of a
spec-pinned hand-rolled subset.

## What Changes

- **Dependency policy amended**: `AGENTS.md`'s stdlib-first rule is
  amended (each prior addition — PyJWT, jsonschema — was a flagged
  amendment; this is the next) to approve `fastapi`, `pydantic`,
  `fastmcp`, and `uvicorn` as runtime dependencies.
- **ui-api ported to FastAPI**: `src/offtake/webapi/` (routes/auth/
  payloads package) moves from `ThreadingHTTPServer` + `route_request`
  string dispatch to FastAPI routers with Pydantic request/response
  models, served by uvicorn behind Caddy (same port, same
  `python -m offtake.webapi` entrypoint). **Behavior-preserving for
  clients**: every spec'd error envelope (401/403/404/405/503
  `store_unavailable`), the guard order (bearer → device signature →
  session), the fail-closed `declared_permission` mapping, and every
  endpoint payload remain byte-identical — the existing specs are the
  port's acceptance contract.
- **New: generated API documentation**: the OpenAPI document FastAPI
  derives from the routed + validated surface is served by ui-api
  (`/openapi.json`, interactive `/docs`), replacing documentation drift
  risk with generation from the same definitions that validate requests.
- **MCP server adopts FastMCP**: supersedes `add-mcp-server` design D5
  (hand-rolled, spec-pinned MCP subset). That change's design must be
  amended before it implements; its `agent-access` spec delta is
  implementation-agnostic and unchanged.
- **Test harness preserved in spirit**: the pure in-process request path
  (no sockets, hermetic, fast) that ~25 `test_webapi_*` files and the
  rbac property tests rely on is re-established on the FastAPI stack
  (in-process ASGI transport) rather than dropped.

## Capabilities

### New Capabilities

- `api-docs`: ui-api serves a machine-readable OpenAPI document of its
  own HTTP surface, generated from the same route definitions and
  request/response models that serve and validate live traffic, plus an
  interactive documentation page.

### Modified Capabilities

- none — the port is behavior-preserving by contract: the uniform error
  envelopes (`login`, `authorization`, `audit`, `ci`, `prod-apply`,
  `run-alerting`, …), authorization guard order, and run/data endpoints
  keep their existing requirements verbatim; nothing observable changes
  except the new `api-docs` surface.

## Impact

- **Code**: `src/offtake/webapi/` (routes/auth/payloads → routers,
  dependencies, exception handlers; `server.py`/`__main__.py` → uvicorn
  launcher preserving `python -m offtake.webapi`), possibly
  `src/offtake/mcp` when `add-mcp-server` applies on FastMCP.
- **Dependencies**: `pyproject.toml` + `AGENTS.md` Conventions +
  `runner/Dockerfile` image (fastapi, uvicorn, pydantic, fastmcp).
- **Tests**: port of `tests/test_webapi*.py` (~25 files), rbac/credential
  property tests, and `tests/test_contract_properties.py` — assertions
  stay, only the in-process call path changes; envelope parity proven
  spec-by-spec.
- **Docs**: `AGENTS.md` (stdlib-first amendment), `docs/ui.md`
  (endpoint table gains the docs routes; generated doc becomes the
  source of truth), `docs/architecture.md` (ui-api component row).
- **Sequencing**: lands on top of the completed
  `add-object-store-snapshots` (clean gate, package-split webapi — the
  single swap point is `routes.py` + `server.py`); `add-mcp-server` must
  amend design D5 (FastMCP) before its implementation tasks run.
- **Risk**: guard-order and envelope parity during the port — mitigated
  by keeping the existing test suite as the acceptance bar and a
  spec-by-spec sweep before merge.
