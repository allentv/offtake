# dev-proxy Specification

## Purpose

Give developers on a workstation first-class, in-network access to the
stack: a browser-approved device grant binds a locally held keypair to an
authenticated identity, and a local unix-socket proxy forwards requests as
that identity — while every authorization decision stays server-side,
resolved fresh on each request.

## Requirements

### Requirement: Device login registers a revocable grant through the stack

The system SHALL provide `offtake dev login`, which generates a device
keypair, opens the stack's device-approval page for browser authentication
(seam: `add-login`), and — only after the authenticated identity approves —
registers a server-side device grant binding `device_id` and the public key
to that identity; a denied, abandoned, or unauthenticated approval SHALL
leave no grant.

#### Scenario: Successful registration

- **WHEN** a developer runs `offtake dev login`, authenticates in the
  browser, and approves the displayed device (label and key fingerprint)
- **THEN** the server stores a grant binding the device_id and public key
  to that identity
- AND the CLI exits 0 with the device recorded locally

#### Scenario: Approval page without a session

- **WHEN** the device-approval page is opened with no authenticated session
- **THEN** the developer is taken through the login flow first
- AND no grant exists until approval completes

#### Scenario: Approval denied or abandoned

- **WHEN** the authenticated identity denies the pending device, or the
  one-time registration expires before approval
- **THEN** no grant is created
- AND the CLI reports the denial or expiry and exits 2

#### Scenario: Approval served by another control-plane process

- **WHEN** the pending registration was created through one control-plane
  process and its poll and approval are served by another process sharing
  the same store
- **THEN** the approval registers the grant and the CLI completes within
  the registration's time-to-live

### Requirement: The proxy holds identity only, never authorization material

The proxy's local state SHALL contain only the device private key, the
device's identity record (device id, authenticated subject, stack
endpoint), and the public key — and SHALL NOT contain session cookies,
claims-bearing tokens, roles, or warehouse/Airflow credentials.

#### Scenario: Local state inspected

- **WHEN** the proxy state directory is examined after `offtake dev login`
- **THEN** it contains the device private key and the identity record only
- AND no session token, role claim, or warehouse/Airflow credential is
  present anywhere in it

### Requirement: The forwarding agent listens only on an owner-restricted unix socket

`offtake dev up` SHALL listen on a unix socket with 0600 permissions under
the invoking user's state directory and SHALL NOT open a TCP listener of
its own; only the same OS user may connect.

#### Scenario: Socket permissions

- **WHEN** the agent is running
- **THEN** the socket file exists with owner-only (0600) permissions

#### Scenario: Another local user connects

- **WHEN** a different OS user attempts to connect to the socket
- **THEN** the connection is refused by the operating system
- AND no request reaches the proxy or the stack

### Requirement: Proxied requests are proof-of-possession authenticated end to end

Every request SHALL carry a device signature over its method, path, body,
and timestamp; the server SHALL verify it against the grant's public key
and reject unsigned, forged, or stale-signed requests with the standard 401
error envelope — the proxy forwarding a request MUST NOT by itself
establish identity.

#### Scenario: Signed request passes

- **WHEN** a CLI subcommand sends a fresh device-signed request through a
  running proxy and the grant is active
- **THEN** the server verifies the signature against the stored public key
  and serves the request as that identity

#### Scenario: Forged or unsigned request

- **WHEN** a request arrives without a valid device signature or with a
  signature that does not match any grant
- **THEN** the server returns the standard 401 error envelope
- AND no identity is attached to the request

#### Scenario: Stale replay

- **WHEN** a correctly signed request is replayed outside the accepted
  timestamp window
- **THEN** the server rejects it with the standard 401 error envelope

### Requirement: Authorization is resolved server-side on every request

The server SHALL resolve the request's identity reference to roles fresh
on every request (role semantics and enforcement: the `add-rbac` hand-off),
and the proxy SHALL forward only the identity reference — never cached
roles — so a role change applies to the very next request without re-login.

#### Scenario: Role changed mid-session

- **WHEN** an administrator changes a developer's roles while that
  developer's proxy is running and authenticated
- **THEN** the next proxied request is authorized under the new roles
- AND no re-login or proxy restart is required

#### Scenario: Proxy state audited for roles

- **WHEN** the proxy's state and forwarded headers are inspected
- **THEN** they carry the identity reference and device signature only
- AND no role or permission claims

### Requirement: A rejected identity triggers the re-login flow

When the server answers 401 because the grant is unknown or revoked, the
CLI SHALL relay the failure, instruct the developer to re-run
`offtake dev login`, and exit 2 — it SHALL NOT retry with cached
credentials or fall back to a less-authenticated path.

#### Scenario: Revoked grant used

- **WHEN** an admin revokes a device grant and that device's CLI next
  calls a stack-backed subcommand
- **THEN** the request fails with the standard 401 envelope relayed to the
  CLI
- AND the CLI output instructs re-running `offtake dev login`
- AND the exit code is 2

#### Scenario: After re-login

- **WHEN** the developer completes `offtake dev login` again with an
  active identity
- **THEN** proxied requests succeed without any other local change

### Requirement: Every CLI subcommand resolves the stack endpoint by documented precedence

Existing subcommands SHALL resolve the stack endpoint with this precedence:
explicit `--endpoint` flag, then `OFFTAKE_ENDPOINT` environment variable,
then a running local proxy, then no endpoint — and with no endpoint the
subcommand behaves exactly as it does today (local-only, no error). The
precedence SHALL be documented.

#### Scenario: Flag beats environment

- **WHEN** both `--endpoint` and `OFFTAKE_ENDPOINT` are set
- **THEN** the flag's value wins

#### Scenario: Environment beats proxy

- **WHEN** `OFFTAKE_ENDPOINT` is set and the local proxy is running
- **THEN** requests go directly to the environment's endpoint, not through
  the proxy

#### Scenario: Proxy present, nothing explicit

- **WHEN** no flag or environment override is set and the local proxy is
  running
- **THEN** stack-backed calls are routed through the proxy's unix socket

#### Scenario: Nothing configured

- **WHEN** no flag, no environment override, and no running proxy exist
- **THEN** the subcommand runs in local-only mode exactly as before this
  change, with exit code unaffected

### Requirement: The stack reports its dbt version pin

The stack SHALL expose `GET /api/version`, returning the dbt version its
runner is pinned to (`{"dbt_version": "<version>"}` or an explicit null
when unpinned), and SHALL keep that pin in sync with the dbt binary the
stack ships; `offtake doctor` fetches this value over the resolved
endpoint.

#### Scenario: Pin reported

- **WHEN** the version endpoint is queried on a pinned stack
- **THEN** it returns 200 with a `dbt_version` value matching the dbt
  binary the stack ships

#### Scenario: Stack unpinned

- **WHEN** the stack reports no dbt version pin
- **THEN** the endpoint returns 200 with an explicit null `dbt_version`
- AND `offtake doctor` reports the missing pin as a configuration problem

### Requirement: Doctor validates the local setup

`offtake doctor` SHALL check, in one invocation: the dbt binary is
present; the local dbt version equals the stack-reported pin;
`profiles.yml` renders with `OFFTAKE_CI_SCHEMA`; `offtake.jobs.yml` passes
`parse_job_spec`; the device grant is valid; and the artifact store is
reachable — reporting each failing check by name.

#### Scenario: Everything healthy

- **WHEN** all six checks pass
- **THEN** doctor prints each check as passed
- AND exits 0

#### Scenario: dbt missing or version mismatched

- **WHEN** the dbt binary is absent, or its version differs from the
  stack's reported pin
- **THEN** doctor names the failing check (missing binary or the local
  versus pinned versions)
- AND exits 2

#### Scenario: Grant invalid or store unreachable

- **WHEN** the device grant is missing or revoked, or the artifact store
  endpoint cannot be reached
- **THEN** doctor names each failing check
- AND exits 2

### Requirement: Doctor uses the CLI's 0/1/2 exit contract

`offtake doctor` SHALL exit 0 when every check passes, 2 when any check
identifies a configuration problem (missing/mismatched tooling, unrenderable
profiles, invalid job spec, invalid grant, unreachable store, missing pin),
and 1 only when a check's own execution fails for a non-configuration
reason.

#### Scenario: Configuration problems exit 2

- **WHEN** one or more checks report configuration problems
- **THEN** doctor exits 2 after reporting all of them

#### Scenario: Check itself fails at runtime

- **WHEN** a check cannot complete for a reason that is not a
  configuration defect (for example the version endpoint errors while the
  local environment is otherwise valid)
- **THEN** doctor reports the failed check
- AND exits 1

#### Scenario: Grant check without a stack endpoint

- **WHEN** no endpoint is resolved (no flag, no environment, no running
  proxy)
- **THEN** stack-dependent checks report that no stack endpoint could be
  resolved
- AND doctor exits 2
