# agent-access Specification

## Purpose

Lets AI agents query the Offtake control plane through the Model Context
Protocol as a pure facade: every tool forwards 1:1 to an existing
`ui-api` contract over stdio or streamable-HTTP, with authorization
delegated to machine credentials and roles defined elsewhere.

## Requirements

### Requirement: The v1 tool surface maps 1:1 to existing contracts

Each v1 tool's result SHALL be exactly the JSON body of its mapped
endpoint (or the same body an equivalent CLI `--format json` command
would emit, should one exist), returned unmodified; the MCP layer SHALL
not add, remove, rename, or transform fields.

#### Scenario: Complete tool-to-endpoint mapping

- **GIVEN** the MCP server is running
- **WHEN** the client requests the tool list
- **THEN** `list_runs` maps to `GET /api/runs[?job=name]`
- **AND** `get_run` maps to `GET /api/runs/{run_id}`
- **AND** `get_run_results` maps to `GET /api/runs/{run_id}/results`
- **AND** `get_blast_radius` maps to `GET /api/runs/{run_id}/blast-radius`
- **AND** `get_lineage` maps to `GET /api/lineage`
- **AND** `get_catalog` maps to `GET /api/catalog`
- **AND** `get_freshness` maps to `GET /api/freshness`
- **AND** `list_jobs` maps to `GET /api/jobs`
- **AND** `doctor` maps to `GET /api/health`

#### Scenario: Result equals the endpoint's payload

- **GIVEN** `GET /api/lineage` returns a lineage graph payload
- **WHEN** a client invokes `get_lineage`
- **THEN** the tool result contains that exact payload, field for field

### Requirement: Every tool declares a JSON Schema input schema

Each tool SHALL be advertised with a name, a description, and a JSON
Schema `inputSchema` describing its parameters; parameters that the
underlying endpoint requires (such as a run id) SHALL be marked
required, and optional endpoint query parameters SHALL be optional.

#### Scenario: Tool advertisement

- **WHEN** the client requests the tool list on either transport
- **THEN** each entry exposes `name`, `description`, and a JSON Schema
  `inputSchema`

#### Scenario: Required versus optional parameters

- **GIVEN** the tool list is retrieved
- **WHEN** the schemas for `get_run` and `list_runs` are inspected
- **THEN** `get_run` marks `run_id` as required
- **AND** `list_runs` marks `job` as optional (mirroring
  `GET /api/runs?job=` being optional)

### Requirement: Both transports expose the identical tool surface

The server SHALL serve the same MCP session over stdio (for local
agents) and over streamable-HTTP (for remote access), and the two
transports SHALL advertise the same tool names, input schemas, results,
and error behavior.

#### Scenario: Surface parity

- **GIVEN** one server build running in stdio mode and an equivalent
  deployment serving streamable-HTTP
- **WHEN** a client lists tools on each
- **THEN** both lists contain the same v1 tool names with the same input
  schemas

#### Scenario: Same invocation, same result

- **GIVEN** the same control-plane state
- **WHEN** the same tool is invoked through stdio and through
  streamable-HTTP
- **THEN** both return the same payload for the same underlying endpoint

### Requirement: The HTTP transport authenticates with a bearer machine credential

Streamable-HTTP requests SHALL carry `Authorization: Bearer` with a
machine credential whose scope includes `agent:read`; credential
validity SHALL be judged by the machine-credential contract defined in
`add-machine-credentials`, never by anything stored or issued by the
MCP layer. The requester's effective permission SHALL be constrained by
roles resolved fresh from `add-rbac` on every request, so a role change
takes effect on the next request without re-authentication.

#### Scenario: Request without a credential

- **WHEN** a streamable-HTTP tool call arrives with no bearer credential
- **THEN** it is rejected and the rejection is surfaced as a tool error
  carrying the standard error envelope with a 401 status

#### Scenario: Credential lacks the agent scope

- **GIVEN** a machine credential whose scope does not include
  `agent:read`
- **WHEN** it is presented on a v1 tool call
- **THEN** the call is denied with the uniform error envelope
- **AND** no upstream endpoint is consulted

#### Scenario: Role change applies without re-login

- **GIVEN** an authenticated caller whose role is later changed in
  `add-rbac` state
- **WHEN** the caller invokes a read tool again with the same credential
- **THEN** the response reflects the newly resolved role with no
  credential re-issue or re-authentication

### Requirement: Tool errors surface the uniform error envelope

When the underlying contract fails, the tool call SHALL fail as an MCP
tool error carrying that contract's `error.code` and `error.message`
verbatim; the MCP layer SHALL not invent, rename, or swallow error
codes.

#### Scenario: Unknown run

- **GIVEN** no run exists with id `nope`
- **WHEN** `get_run` is invoked with `run_id: "nope"`
- **THEN** the tool error carries code `not_found` and the upstream
  message

#### Scenario: Missing lineage snapshot

- **GIVEN** no run snapshot and no `prod` manifest exist
- **WHEN** `get_lineage` is invoked
- **THEN** the tool error carries the endpoint's 404 error envelope

### Requirement: The facade introduces no behavior of its own

The MCP layer SHALL introduce no behavior not expressible in the
underlying contracts, SHALL hold no server-side storage or state of its
own, and SHALL define no credentials, tokens, roles, or business logic.
MCP protocol/spec-version upgrades SHALL touch only the facade layer:
tool names, input schemas, results, and error codes SHALL be unchanged
by an MCP spec-version change.

#### Scenario: Protocol upgrade is invisible to tool consumers

- **GIVEN** two server builds differing only in supported MCP spec
  version
- **WHEN** the same tool is invoked through each
- **THEN** the tool name, input schema, result payload, and error codes
  are identical

#### Scenario: No local shadow state

- **GIVEN** a credential revoked through the machine-credential contract
- **WHEN** that credential is next presented to the MCP server with no
  other configuration change
- **THEN** the request is rejected — the MCP layer holds no copy that
  could still authorize it

### Requirement: The v1 tool surface is read-only

v1 SHALL expose no tool that starts, reruns, or approves anything; the
read tools listed in the mapping requirement are the complete v1
surface.

#### Scenario: No write tools in v1

- **WHEN** a client lists tools on a v1 server
- **THEN** no tool named `trigger_ci`, `rerun`, or `approve_apply`
  is present

### Requirement: v2 write tools are gated behind their dependencies

`trigger_ci`, `rerun`, and `approve_apply` SHALL be registered only
after `add-rbac`, `add-prod-apply-approval`, and `add-audit-log` have
all landed; until then they are specified in this delta but are not
implementable.

#### Scenario: Pre-dependency server exposes no write tools

- **GIVEN** `add-prod-apply-approval` or `add-audit-log` has not landed
- **WHEN** a client lists tools
- **THEN** only the v1 read tools are present

#### Scenario: Server after all gates land may register write tools

- **GIVEN** all three gating changes have landed
- **WHEN** a client lists tools on the v2 server
- **THEN** `trigger_ci`, `rerun`, and `approve_apply` are present
  alongside the v1 read tools

### Requirement: Registered write tools map 1:1 and are audited

When registered, each v2 tool SHALL map 1:1 to its endpoint —
`trigger_ci` → `POST /api/jobs/{name}/run`, `rerun` →
`POST /api/runs/{run_id}/rerun`, `approve_apply` → the approval
endpoint introduced by `add-prod-apply-approval` — SHALL require scope
`agent:write` constrained by the caller's current role, and each
invocation SHALL be recorded in the audit log.

#### Scenario: v2 tool with sufficient scope

- **GIVEN** all three gating changes have landed
- **WHEN** a caller with scope `agent:write` and a sufficient role
  invokes `trigger_ci`
- **THEN** the underlying endpoint is called with the supplied arguments
- **AND** an audit-log entry records the invocation

#### Scenario: v2 tool without write scope

- **GIVEN** all three gating changes have landed
- **WHEN** a caller whose credential lacks `agent:write` invokes
  `rerun`
- **THEN** the call is denied with the uniform error envelope
- **AND** no run is triggered
