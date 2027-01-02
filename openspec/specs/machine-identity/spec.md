# machine-identity Specification

## Purpose

Machine identity for non-human clients: admin-issued, server-hashed,
revocable and rotatable bearer credentials with an extensible scope set,
validated on `ui-api` through the same guard as human sessions, plus an
optional discovery-based OIDC workload-identity exchange and a headless
`OFFTAKE_TOKEN` consumption contract.

## Requirements

### Requirement: Credentials are admin-issued and revealed exactly once

Issuing a machine credential SHALL require the admin role (resolved per
the RBAC contract), SHALL return the opaque token exactly once in the
issuance response (API) or on stdout (CLI), and SHALL persist only a
one-way hash — no listing, logging, or later read SHALL reveal the token.

#### Scenario: Issuance returns the token once

- **WHEN** an admin issues a credential with name `ci` and scope `ci:run`
- **THEN** the response contains the credential id and the full token
- AND a subsequent list of credentials contains no token value

#### Scenario: Non-admin issuance is denied

- **WHEN** an authenticated identity without the admin role requests
  issuance through the API
- **THEN** the request is rejected with a 403 error envelope
- AND no credential is created

#### Scenario: Storage holds no usable secret

- **WHEN** the credential store is examined at rest, whichever backend the
  configured store root selects
- **THEN** it contains only one-way hashes and metadata (id, name,
  scopes, timestamps)
- AND no value that can be presented as a token

#### Scenario: The stored credential survives a control-plane restart

- **WHEN** the control-plane process restarts while the store retains its
  data
- **THEN** the previously issued credential still authenticates
- AND it still carries the same id, name, and scopes

### Requirement: Credentials are individually revocable and rotatable

The system SHALL invalidate a credential immediately on revocation, and
SHALL support rotation that replaces the token's secret while keeping the
credential's id, name, and scopes — the old token SHALL stop working at
rotation and the new token SHALL be revealed exactly once.

#### Scenario: Revoke takes effect on the next request

- **WHEN** a previously valid token is presented after its credential is
  revoked
- **THEN** the request is rejected with a 401 error envelope

#### Scenario: Rotate invalidates the old token

- **WHEN** an admin rotates a credential
- **THEN** a new token is issued exactly once
- AND the previous token is rejected with a 401 error envelope
- AND the credential keeps its id, name, and scopes

### Requirement: Bearer tokens authenticate API requests through one validation path

`ui-api` SHALL accept `Authorization: Bearer <token>` as an alternative
to the session cookie on every protected route (all routes except health
and the authentication routes), validating it server-side in the same
guard that validates sessions. Missing, malformed, unknown, expired, or
revoked tokens SHALL yield the standard `401` error envelope with code
`unauthorized`. Basic credentials SHALL not authenticate.

#### Scenario: Valid token

- **WHEN** a protected route is requested with a valid bearer token
- **THEN** the request is processed as authenticated
- AND no session cookie is required

#### Scenario: Invalid token

- **WHEN** a protected route is requested with an unknown or malformed
  bearer token
- **THEN** the standard error envelope is returned with status 401 and
  code `unauthorized`

#### Scenario: Basic auth is not a machine credential

- **WHEN** a protected route is requested with the Airflow API password
  as HTTP Basic credentials
- **THEN** the request is rejected with the 401 error envelope

#### Scenario: Session requests still pass

- **WHEN** a protected route is requested with a valid session cookie and
  no Authorization header
- **THEN** the request is processed as authenticated by the session path

### Requirement: Routes declare required scopes from an extensible registry

Each protected route SHALL declare, in an extensible registry, the set
of scopes that satisfy it; a route with no registry entry SHALL admit no
bearer credential, and registering a new scope or mapping SHALL NOT
require changing the validation path.

#### Scenario: Trigger routes accept ci:run or agent:write

- **WHEN** a valid credential with scope `ci:run` requests
  `POST /api/jobs/{name}/run`
- **THEN** the request is processed as authorized
- AND a credential with only `agent:write` is also authorized for that
  route and for `POST /api/runs/{run_id}/rerun`

#### Scenario: Read routes accept artifacts:read or agent:read

- **WHEN** a valid credential with only `artifacts:read` requests
  `GET /api/runs`
- **THEN** the request is processed as authorized
- AND a credential with only `agent:read` is also authorized for the
  read routes (`/api/jobs`, `/api/runs*`, `/api/lineage`, `/api/catalog`,
  `/api/freshness`)

#### Scenario: Missing scope is refused

- **WHEN** a valid credential with only `ci:run` requests
  `GET /api/runs`
- **THEN** the standard error envelope is returned with status 403 and
  code `insufficient_scope`

#### Scenario: Unmapped route admits no bearer credential

- **WHEN** a valid credential with any scope requests a protected route
  that has no registry entry
- **THEN** the standard error envelope is returned with status 403 and
  code `insufficient_scope`

#### Scenario: Reserved write scope

- **WHEN** an admin issues a credential with scope `artifacts:write`
- **THEN** the scope is accepted by the registry even though no API
  route requires it yet

### Requirement: Effective authority is stored scopes intersected with roles

A bearer credential's effective scopes SHALL be its stored scopes
intersected with the scopes its identity's roles grant, with identity→
roles resolved fresh on every request — so role changes apply to live
credentials with no re-issue and no re-login, and a credential can never
exceed its roles even when its stored scopes are broader.

#### Scenario: Role reduction applies immediately

- **WHEN** an identity's roles are changed to grant fewer scopes and that
  identity presents a still-valid credential with broader stored scopes
- **THEN** the next request's effective scopes reflect the new roles
- AND routes outside the reduced set return 403 `insufficient_scope`

#### Scenario: Credential narrower than roles

- **WHEN** an identity holding roles that grant several scopes presents a
  credential issued with only `artifacts:read`
- **THEN** the credential can access only routes satisfiable by
  `artifacts:read`

### Requirement: Headless clients authenticate with OFFTAKE_TOKEN

Programmatic clients (CLI, CI pipelines, scripts) SHALL authenticate to
`ui-api` by sending the token from the `OFFTAKE_TOKEN` environment
variable as `Authorization: Bearer`. With the variable unset the request
carries no credential and is refused like any unauthenticated request;
the reference pipeline and `docs/ci.md` SHALL wire this variable as the
only programmatic credential.

#### Scenario: CI run with a token

- **WHEN** a CI step with `OFFTAKE_TOKEN` set calls a protected `ui-api`
  route with the Bearer header built from that variable
- **THEN** the request is authenticated as that credential

#### Scenario: Token variable unset

- **WHEN** a CI step without `OFFTAKE_TOKEN` calls a protected route
- **THEN** the request is rejected with the 401 error envelope

### Requirement: The Airflow API password stays out of the client trust path

No `ui-api` route SHALL authenticate a client with the Airflow REST
password, and no API response, error, or issued credential SHALL contain
it — it remains only as the server-side credential `ui-api` uses to reach
Airflow. Machine clients authenticate exclusively with session or bearer
credentials.

#### Scenario: Password is never surfaced

- **WHEN** any API response (success or error) is inspected
- **THEN** it contains no Airflow REST password value

#### Scenario: Server-side proxy unaffected

- **WHEN** an authenticated client requests run history
- **THEN** `ui-api` still reaches Airflow with its server-side
  credentials and returns the data

### Requirement: Workload identity exchange swaps a provider OIDC token for a credential

An optional, discovery-based endpoint SHALL exchange a workload OIDC
token for a standard stored machine credential: after resolving the
provider through its discovery document and validating signature,
issuer, audience, and expiry, it issues a credential whose scopes are
the claim-mapped scopes intersected with the configured allowed scopes.
No provider-specific configuration beyond the issuer URL SHALL be
required, and a failed exchange SHALL yield the 401 error envelope.

#### Scenario: Valid workload token

- **WHEN** the endpoint is presented a valid OIDC token from the
  configured issuer
- **THEN** a stored machine credential is created and its token returned
  once
- AND the credential's scopes are the claim-mapped scopes limited to the
  configured allowed scopes
- AND the credential can be revoked like an admin-issued one

#### Scenario: Wrong audience

- **WHEN** the presented token was minted for a different audience
- **THEN** the request is rejected with the 401 error envelope
- AND no credential is created

#### Scenario: Exchange not configured

- **WHEN** the endpoint is called with no issuer configured
- **THEN** the request is rejected with the 401 error envelope
