# authorization Specification

## Purpose

Give every ui-api request a precisely defined answer to "who may do this":
three roles bound to the authenticated identity, resolved fresh from server
state on every request, a fixed permission mapping, a fail-closed first boot,
and an admin-only role-management API — with machine authority capped by the
intersection of role and credential scopes.

## Requirements

### Requirement: Roles are assigned per authenticated subject

The system SHALL hold role assignments in server-side state keyed by the
exact subject reported by the authenticated session (`add-login`) or by a
machine credential (`add-machine-credentials`). The store SHALL map subjects
to roles only: single-tenant, with no tenant scoping anywhere — multi-tenancy
is not part of the system.

#### Scenario: Viewer reads but does not write

- **WHEN** a subject assigned `viewer` requests a read API (e.g.
  `GET /api/lineage`) and then a run trigger (`POST /api/jobs/{name}/run`)
- **THEN** the read request is served
- AND the trigger is rejected with the 403 error envelope

#### Scenario: One store keys humans and machines alike

- **WHEN** a human session subject and a machine credential subject each hold
  a role assignment
- **THEN** both are authorized from the same subject-keyed store

### Requirement: Roles are cumulative

`admin` SHALL include every `developer` permission and every `viewer`
permission, and `developer` SHALL include every `viewer` permission; a
subject needs only its own single role assigned.

#### Scenario: Admin holds developer and viewer permissions

- **WHEN** a subject assigned `admin` requests a read API and then a dev run
  trigger
- **THEN** both requests are served with no other role assigned to the
  subject

### Requirement: Authorization is resolved fresh on every request

Every request SHALL be authorized by resolving the request's identity to its
current roles from server state at that moment; no role, permission, or claim
SHALL be carried in the session cookie, the session record, or any token.
A role assignment or revocation SHALL take effect on the identity's very next
request without any re-login, and SHALL apply equally to already-valid
sessions and to machine credentials.

#### Scenario: Demotion applies without re-login

- **WHEN** an admin revokes or lowers the role of a subject holding a valid
  session, and that subject's next gated request arrives
- **THEN** the request is decided under the subject's new role
- AND no logout, session expiry, or re-authentication was required

#### Scenario: Promotion applies without re-login

- **WHEN** an admin raises a subject's role from `viewer` to `developer` and
  the subject's next request is a dev run trigger
- **THEN** the trigger is authorized under the new role

### Requirement: Authorization denials use the uniform 403 envelope

A request from an authenticated identity that lacks the required permission
SHALL be rejected with HTTP 403 and the standard error envelope
`{"error": {"code": "forbidden", "message": ...}}`, SHALL NOT execute any
side effect of the called endpoint, and SHALL NOT be confused with 401: a
request with no valid session is rejected 401 by the login guard before
authorization runs.

#### Scenario: Forbidden trigger has no side effect

- **WHEN** a `developer` subject calls an admin-only endpoint (e.g.
  `DELETE /api/roles/{subject}`)
- **THEN** HTTP 403 with the `forbidden` error envelope is returned
- AND the role store is unchanged

#### Scenario: Unauthenticated stays 401

- **WHEN** a request with no valid session reaches a gated route
- **THEN** the response is the 401 envelope from the login layer
- AND no 403 is produced for an identity that was never authenticated

### Requirement: Read APIs require at least the viewer role

The read routes — `GET /api/jobs`, `GET /api/runs` (list, run detail,
results, blast-radius, artifact download), `GET /api/freshness`,
`GET /api/lineage`, `GET /api/catalog` — SHALL be served to any subject
assigned `viewer` or above.

#### Scenario: Viewer can read everything listed

- **WHEN** a `viewer` subject requests each read route in turn
- **THEN** every request succeeds

### Requirement: Run, rerun, and preview routes require at least the developer role

`POST /api/jobs/{name}/run` for a non-apply job, `POST /api/runs/{run_id}/rerun`
for a non-apply run, and the develop-preview routes (`POST /api/develop/...`,
owned by `add-develop-preview`) SHALL require `developer` or `admin`.

#### Scenario: Developer triggers a dev run

- **WHEN** a `developer` subject triggers a non-apply job, reruns a
  non-apply run, and calls a develop-preview endpoint
- **THEN** all three requests are served

#### Scenario: Viewer cannot trigger anything

- **WHEN** a `viewer` subject calls `POST /api/jobs/{name}/run`
- **THEN** the response is the 403 envelope
- AND no run is started

### Requirement: Admin-managed routes require the admin role

These routes SHALL require `admin`: machine-credential issue and revoke
(`add-machine-credentials`), environment and notification settings including
test notifications (`add-environment-settings`, `add-notification-settings`),
CI event-ingress management (`add-ci-event-ingress`), and role management
(`GET /api/roles`, `PUT /api/roles/{subject}`, `DELETE /api/roles/{subject}`).

#### Scenario: Developer is denied an admin route

- **WHEN** a `developer` subject calls `GET /api/roles`
- **THEN** the response is the 403 envelope

#### Scenario: Admin is served an admin route

- **WHEN** an `admin` subject calls the same route
- **THEN** the role assignments are returned

### Requirement: Routes without a declared permission require admin

Any ui-api route whose permission is not declared in this specification SHALL
require the `admin` permission — the fail-closed default for future
endpoints. `GET /api/health` and the authentication routes (`/api/auth/*`)
are exempt from authorization; they keep whatever authentication their own
specifications demand.

#### Scenario: Undeclared route requires admin

- **WHEN** a future route with no declared permission is called by a
  `developer` subject
- **THEN** the response is the 403 envelope
- **WHEN** an `admin` subject calls the same route
- **THEN** the request is served

### Requirement: The prod-apply path requires admin

Every route that executes or authorizes a prod apply SHALL require `admin`:
today that is `POST /api/jobs/{name}/run` for an `apply: true` job and rerun
of an apply run; once `add-prod-apply-approval` lands, every endpoint that
change adds. This requirement pins only the role each route demands — the
request/approve workflow mechanics are owned by `add-prod-apply-approval`
and are not restated here.

#### Scenario: Developer cannot cause a prod apply directly

- **WHEN** a `developer` subject calls `POST /api/jobs/{name}/run` for an
  `apply: true` job
- **THEN** the response is the 403 envelope
- AND no apply run is queued

#### Scenario: Approval endpoints demand admin

- **WHEN** a `developer` subject calls a prod-apply approval endpoint added
  by `add-prod-apply-approval`
- **THEN** the response is the 403 envelope
- **WHEN** an `admin` subject calls the same endpoint
- **THEN** the request proceeds to that change's own workflow validation

### Requirement: Machine effective permissions are the intersection of role and scopes

For a request authenticated by a machine credential, the effective
permissions SHALL be the intersection of the permissions of the credential
subject's assigned role and the permissions granted by the credential's
scopes; a permission outside that intersection SHALL be denied with the 403
envelope. A machine subject's role change SHALL take effect on its next
request under the same freshness rule as human sessions.

#### Scenario: Role grants more than the scopes allow

- **WHEN** a machine credential for a subject assigned `admin` carries only
  the `read` scope and calls a settings route
- **THEN** the request is rejected with the 403 envelope
- AND a read route on the same credential succeeds

#### Scenario: Scopes grant more than the role allows

- **WHEN** a machine credential for a subject assigned `viewer` carries the
  `run-dev` scope and calls `POST /api/jobs/{name}/run`
- **THEN** the request is rejected with the 403 envelope

#### Scenario: Revoking the machine's role applies next request

- **WHEN** an admin revokes the role of a machine credential's subject while
  the credential itself remains valid
- **THEN** the credential's next request is decided under the new (absent)
  role
- AND no credential reissue was needed

### Requirement: Machine scopes come from the permission vocabulary

Scopes SHALL be drawn from the permission vocabulary this specification
defines (`read`, `run-dev`, `prod-apply`, `credentials`, `settings`,
`event-ingress`, `roles`); a scope value outside that vocabulary SHALL grant
nothing. A machine credential whose subject has no assigned role, or no
scopes, SHALL have no effective permissions.

#### Scenario: Unknown scope grants nothing

- **WHEN** a machine credential carries a scope value not in the vocabulary
  and calls any gated route
- **THEN** the request is rejected with the 403 envelope

#### Scenario: Unscoped machine has no permissions

- **WHEN** a machine credential for an `admin` subject with no scopes calls a
  read route
- **THEN** the request is rejected with the 403 envelope

### Requirement: The initial admin comes from an explicit bootstrap

On startup, when the role store is empty, the system SHALL record the
subjects named in `OFFTAKE_BOOTSTRAP_ADMINS` (comma-separated) with the
`admin` role. When the role store is non-empty, the bootstrap variable SHALL
confer nothing, so a role revoked through the API cannot silently return on
restart. There is no implicit admin: a subject not present in the store
starts with no role.

#### Scenario: Fresh install seeds its admins

- **WHEN** the stack starts for the first time with
  `OFFTAKE_BOOTSTRAP_ADMINS=ops@example,dev` and an empty role store
- **THEN** both subjects hold the `admin` role
- AND any other subject holds no role

#### Scenario: Revocation sticks across restart

- **WHEN** an admin is revoked via the API and the server restarts with
  `OFFTAKE_BOOTSTRAP_ADMINS` still set
- **THEN** the store is non-empty at startup and the bootstrap variable is
  ignored
- AND the revoked subject still has no role

### Requirement: Authorization fails closed before roles are configured

While no roles are configured — an empty role store with no bootstrap
matching any authenticated subject — every permission-gated request SHALL be
rejected with the 403 envelope; there SHALL be no state in which an
unconfigured deployment silently grants broad access. Health and the
authentication routes keep working, so a deployment in this state is operable
and diagnosable: the session endpoint still reports the caller's identity and
its (empty) roles.

#### Scenario: Fresh install without bootstrap denies reads

- **WHEN** the stack starts with no bootstrap configuration, a user logs in
  successfully, and then requests `GET /api/lineage`
- **THEN** login succeeds and the session endpoint reports the subject
- AND the lineage request is rejected with the 403 envelope naming that no
  role is assigned

### Requirement: Role assignment is admin-only and cannot orphan the admin role

The system SHALL expose role management as API routes only (no UI in this
delta): list all assignments, set a subject's role to a named valid role, and
revoke a subject's assignment. All of them SHALL require the `admin`
permission. Setting an unknown role name SHALL be rejected as a bad request
with no change. An operation that would remove the last remaining `admin`
SHALL be rejected with a conflict error and no change, so the deployment can
always be administered through the API.

#### Scenario: Non-admin cannot manage roles

- **WHEN** a `developer` subject calls the assign-role route
- **THEN** the response is the 403 envelope

#### Scenario: Admin assigns and it takes effect immediately

- **WHEN** an admin sets subject `sam` to `developer` and `sam`'s next
  request triggers a dev run
- **THEN** the trigger is served under the `developer` role

#### Scenario: Invalid role name rejected

- **WHEN** an admin sets a subject's role to `superuser`
- **THEN** a bad-request error envelope is returned
- AND the store is unchanged

#### Scenario: Last admin cannot be removed

- **WHEN** an admin revokes or demotes the only subject holding `admin`
- **THEN** a conflict error envelope is returned
- AND the store still holds exactly that admin assignment

### Requirement: The session endpoint reports effective roles

The authenticated session introspection response (`GET /api/auth/session`,
the identity seam added by `add-login`) SHALL additionally include the
caller's current effective roles, resolved fresh like any other
authorization decision, so clients can reflect access without guessing.

#### Scenario: Roles shown for a session

- **WHEN** an authenticated request asks for the current session of a subject
  assigned `developer`
- **THEN** the response names the subject, the auth method, and the
  `developer` role

#### Scenario: Roles reflect a change over the same session

- **WHEN** that subject's role is changed to `viewer` and the endpoint is
  called again with the same session
- **THEN** the response reports `viewer`

### Requirement: Authorization decisions emit audit events

The system SHALL publish an in-process audit event whenever authorization
denies a request (identity, required permission, route, decision) and
whenever a role assignment, change, or revocation succeeds (actor, target
subject, old and new role), so `add-audit-log` can persist them. This change
defines emission only; event storage, format, and retention belong to
`add-audit-log`.

#### Scenario: Denial emits an event

- **WHEN** a request is rejected with the 403 envelope
- **THEN** an audit event is emitted naming the subject, the required
  permission, and the route

#### Scenario: Role change emits an event

- **WHEN** an admin changes a subject's role through the role-management API
- **THEN** an audit event is emitted naming the actor, the target subject,
  and the previous and new roles