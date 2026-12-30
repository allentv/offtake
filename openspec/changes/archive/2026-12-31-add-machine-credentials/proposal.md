# Proposal

## Why

Headless clients — CI runners, scripts, AI agents — have no credential of
their own. Today anything that can reach the proxy talks to `ui-api`
unauthenticated, and once `add-login` lands only interactive browser
sessions can authenticate. The stack's one shared secret
(`OFFTAKE_AIRFLOW_API_PASSWORD`, default `offtake`) is a *server-side*
proxy credential between `ui-api` and Airflow — borrowing it as a client
identity would put the Airflow trust path in every CI variable. The
identity contract requires sessions for humans, scoped credentials for
machines, and one validation path; this change is the machine half.

## What Changes

- **Opaque machine credentials**: admin-issued bearer tokens, shown
  exactly once, stored server-side only as one-way hashes, individually
  **revocable** and **rotatable**, each carrying a scope set from an
  extensible registry — initial scopes `ci:run`, `artifacts:read`,
  `artifacts:write`, `agent:read`, `agent:write`.
- **Effective authority = scopes ∩ roles**: a credential's effective
  scopes are its stored scopes intersected with the scopes its roles
  grant, with identity→roles resolved fresh per request. Role definitions
  belong to `add-rbac` (a dependency); this change defines no roles.
- **One validation path on `ui-api`**: `Authorization: Bearer <token>`
  accepted by the same guard that accepts session cookies — `401` for
  missing/invalid/revoked/expired tokens, `403` for a valid credential
  missing the route's required scope, both using the uniform
  `{"error": {"code", "message"}}` envelope. Scope checks apply only to
  bearer credentials; sessions stay governed by roles.
- **Headless consumption contract**: programmatic clients (CLI, CI,
  scripts) authenticate with `OFFTAKE_TOKEN`; the reference pipeline and
  `docs/ci.md` wire it, replacing any shared-secret habit.
- **Optional OIDC workload-identity exchange**: a discovery-based,
  provider-agnostic endpoint swapping a workload OIDC token (e.g. a CI
  job's id-token) for a standard stored machine credential — tests
  stubbed, no network. Static admin-issued tokens remain the baseline
  that works on every runner.
- **Issuance/revocation surface**: minimal admin API plus an
  `offtake credentials` CLI (`issue`, `list`, `revoke`, `rotate`);
  who may issue is the admin role per `add-rbac`.
- **Trust-path cleanup**: retires `OFFTAKE_AIRFLOW_API_PASSWORD` from
  the client trust path — Airflow stays reachable only through `ui-api`'s
  server-side basic-auth proxy; machines never hold it. What remains:
  server-side proxy auth over the compose network and Airflow's own web
  auth.

**BREAKING**: headless clients that reached `ui-api` unauthenticated now
need a token (`401` otherwise); operators must issue a credential before
wiring CI (compose/docs bootstrap covered in the tasks).

### Capabilities

#### New Capabilities

- `machine-identity` — machine credentials: issuance, hashed storage,
  revocation/rotation, scope registry and enforcement, bearer validation
  on `ui-api`, workload-identity exchange, and headless consumption.

#### Modified Capabilities

- none. `login` (from `add-login`, not yet a main spec) keeps owning
  human sessions and the login screen; this change composes with its
  guard rather than changing any of its requirements. Existing main
  specs (`app-shell`, `orchestration`, `run-monitoring`, …) describe
  behavior behind the API and are unchanged.

### Impact

- **Affected code**: `src/offtake/webapi.py` (guard accepts bearer
  credentials; credential admin routes), new credential store/issuance
  module, `src/offtake/cli.py` (`credentials` subcommand, `OFFTAKE_TOKEN`
  client wiring), `docker-compose.yml` (credentials store mount/env),
  `pipelines/reference-ci.sh` + `docs/ci.md` (token wiring), tests.
- **Dependencies (in-flight)**: `add-login` (guard/session seam, reuses
  its PyJWT dependency for OIDC exchange), `add-rbac` (role resolution
  and the admin gate on issuance — this change registers the routes but
  defines no roles).
- **Consumers (do not design here)**: `add-mcp-server` (HTTP transport
  requires `agent:read`; v2 write tools `agent:write`), `add-dev-proxy`
  (may reuse the issuance machinery for device grants), CI ingress /
  runner changes (`ci:run`, `artifacts:read/write`).
- **Contracts untouched**: CLI exit codes (0/1/2), job spec
  `version: 1`, D7 artifact layout, uniform error envelope shape.
- **Out of scope**: human sessions/OIDC login UI (`add-login`),
  role definitions (`add-rbac`), proxy device grants (`add-dev-proxy`),
  MCP facade behavior (`add-mcp-server`), offline/air-gap handling
  (never spec'd).