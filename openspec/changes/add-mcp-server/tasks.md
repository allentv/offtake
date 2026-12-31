# Tasks

## 1. Scaffold and tool schemas

- [ ] 1.1 Create the MCP module with `python -m offtake.mcp` entry point
  and a transport flag (`stdio` default, `http`); verify by running
  `python -m offtake.mcp --help` — usage prints and exit code is 0.
- [ ] 1.2 Commit one JSON Schema file per v1 tool (9 files: `list_runs`,
  `get_run`, `get_run_results`, `get_blast_radius`, `get_lineage`,
  `get_catalog`, `get_freshness`, `list_jobs`, `doctor`) with required
  `run_id` where the endpoint requires it and optional `job` on
  `list_runs`; verify with a test that each file parses as JSON Schema
  and declares `type: object`.

## 2. Session core and read-only tool surface

- [ ] 2.1 Stand up the FastMCP server (D5: framework provides
  `initialize`, `notifications/initialized`, `ping`, `tools/list`,
  `tools/call`) over a single tool registry; verify with unit tests
  asserting the handshake returns the pinned MCP spec version and
  `tools/list` returns exactly the nine v1 tools.
- [ ] 2.2 Implement each read-tool handler as argument translation →
  one `route_request` call → verbatim payload pass-through; verify with
  one test per tool asserting the tool result equals `route_request`'s
  payload field-for-field for a fixture project (covers the spec's
  tool-to-endpoint mapping).
- [ ] 2.3 Map non-2xx `(status, envelope)` results to MCP tool errors
  carrying `error.code` and `error.message` verbatim; verify with tests:
  unknown `run_id` → `not_found` envelope as tool error, missing
  lineage/catalog snapshot → 404 envelope as tool error, wrong method →
  `method_not_allowed`.
- [ ] 2.4 Register each tool so the advertised `inputSchema` equals the
  committed JSON Schema file (D4 — framework-derived or file-fed, the
  equality is the contract); verify with a test asserting the advertised
  schema equals the file contents and that `get_run` marks `run_id`
  required while `list_runs` marks `job` optional.

## 3. Transports

- [ ] 3.1 Wire FastMCP's stdio transport (line-delimited JSON-RPC over
  stdin/stdout) behind the entry point; verify with an integration test
  that spawns `python -m offtake.mcp` (stdio) and completes
  initialize → tools/list → tools/call over pipes.
- [ ] 3.2 Wire FastMCP's streamable-HTTP transport on one endpoint,
  asserting plain-JSON (non-SSE) responses for our tools (the D1
  expectation, checked rather than assumed); verify with an integration
  test posting initialize/tools/list/tools/call to a test server
  instance.
- [ ] 3.3 Verify surface parity per spec: a test asserting both
  adapters' `tools/list` responses have identical names and input
  schemas, and the same `tools/call` returns the same payload against
  the same fixture state.

## 4. Authorization delegation (sequenced after `add-machine-credentials` and `add-rbac` land)

- [ ] 4.1 Enforce `Authorization: Bearer` on the HTTP transport by
  invoking the machine-credential contract's validation seam; verify
  with tests: missing credential → 401 envelope surfaced as tool error
  with no contract consulted, invalid/revoked credential → same, valid
  credential without `agent:read` → denied with uniform envelope.
- [ ] 4.2 Resolve the caller's roles fresh per request via `add-rbac`
  and constrain effective permission; verify with a test where the
  role changes in RBAC state between two calls on the same credential —
  the second response reflects the new role with no re-authentication.
- [ ] 4.3 Route the stdio adapter's launch-environment credential
  through the same validation path; verify with a test: stdio session
  with no/invalid credential is rejected before any contract is
  invoked.
- [ ] 4.4 Confirm no v1 tool is reachable without a valid credential
  plus `agent:read` on either transport; verify with a test enumerating
  all nine tools under denied auth and asserting every call fails with
  the uniform error envelope.

## 5. Facade-stability guardrails

- [ ] 5.1 Add a protocol-conformance integration test using the
  official MCP Python SDK as a **test-only** client through both
  transports (initialize, tools/list, one tools/call); verify the test
  passes with the SDK installed as a dev dependency only (runtime deps
  unchanged in `pyproject.toml`).
- [ ] 5.2 Verify spec-version independence: a test asserting tool
  names, input schemas, results, and error codes are identical across
  builds configured for different supported MCP spec versions (or, if
  only one version is supported, that the negotiation response pins
  exactly that version); test passes.

## 6. Documentation

- [ ] 6.1 Write `docs/mcp.md`: the nine-tool mapping table (tool →
  endpoint), both transports with launch examples, and the bearer
  credential requirement; verify by running the documented stdio launch
  command against `examples/sample_project` and calling `doctor`.
- [ ] 6.2 Record the CLI finding (no `--format json`, no `doctor`
  command in `cli.py`) and the deferred v2 write-tool gate in
  `docs/mcp.md`; verify the doc names the three gated tools and their
  three prerequisite changes.

## 7. Integration checks

- [ ] 7.1 Run the full test suite (pytest) — all new and existing
  tests pass.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied; implementation of v2 write tools (`trigger_ci`, `rerun`,
  `approve_apply`) is a separate future change that must not start
  before `add-rbac`, `add-prod-apply-approval`, and `add-audit-log`
  have all landed.