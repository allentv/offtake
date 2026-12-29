# Proposal

## Why

Authentication lands with `add-login`, but a session still unlocks the whole
API: any signed-in identity can trigger runs, rerun anything, and — until now —
there was no line between a read-only stakeholder and the operator who ships to
prod. The governance wave in flight (`add-prod-apply-approval`,
`add-machine-credentials`, `add-ci-event-ingress`, settings changes) each needs
a precise, centrally enforced answer to "who may do this"; without one, every
change invents its own gate or ships wide open.

## What Changes

- **Role model**: three roles — `viewer`, `developer`, `admin` — held
  server-side, keyed by the authenticated subject (the session subject from
  `add-login`, or the machine credential's subject from
  `add-machine-credentials`). Roles are cumulative: admin ⊇ developer ⊇
  viewer. Single-tenant; multi-tenancy is explicitly out.
- **Per-request authorization middleware** on `ui-api`: every request resolves
  identity → roles from current server state; no claims are stored in tokens
  or sessions, so a role change takes effect on the next request with no
  re-login. Denials return the uniform 403 error envelope. Requests with no
  authenticated identity are rejected 401 by the login guard first.
- **Permission mapping (precise)**:
  - `viewer` = read APIs (jobs, runs, lineage, catalog, freshness, artifacts);
  - `developer` = viewer + trigger/rerun dev & CI runs + develop previews;
  - `admin` = developer + the prod-apply path, issuing/revoking machine
    credentials, environment & notification settings, CI event-ingress
    management, and the role-management API.
  The prod-apply path requires admin — the request/approve workflow mechanics
  stay owned by `add-prod-apply-approval`; this change only pins which role
  every endpoint on that path demands.
- **Machine credentials intersect**: for a machine identity, effective
  permission = role ∩ granted scopes (`add-machine-credentials` defines
  issuance and validation; this change defines the intersection rule).
- **First-boot posture**: an explicit bootstrap env var
  (`OFFTAKE_BOOTSTRAP_ADMINS`) seeds the initial admin(s) into an empty role
  store; before any roles are configured, authorization fails closed — every
  permission-gated request is 403, never accidentally wide open.
- **Role-management API** (admin-only; UI explicitly deferred):
  assign/revoke the role of a subject, list assignments.
- **Audit emit hook**: denials and role changes are published to an in-process
  audit seam; persistence belongs to `add-audit-log` (emit only here).

**BREAKING**: authenticated access no longer implies full API access —
identities with no matching permission get 403 on gated routes, and a fresh
install with no roles configured (and no bootstrap admin) denies everything
except health/auth until configured.

## Capabilities

### New Capabilities

- `authorization` — the role model, per-request authorization, the permission
  mapping, machine credential intersection, first-boot bootstrap and
  fail-closed default, the role-management API, and the audit emit hook.

### Modified Capabilities

- none. Existing specs (`prod-apply`, `dev-isolation`, `orchestration`,
  `app-shell`, …) state WHAT executes and observes; they make no claims about
  who may call the API, so the authorization layer stacks on top of them
  without editing them. Role management has no UI in this delta.

## Impact

- Affected code: `src/offtake/webapi.py` (authorization middleware after the
  auth guard, roles endpoints, 403 envelope), new roles-store module,
  `docker-compose.yml` (bootstrap env default for the documented dev account),
  `docs/ui.md` (endpoint permission column) + new authorization doc section,
  tests.
- Sequencing / hand-offs (named, not duplicated):
  - **`add-login`** (dependency): provides the authenticated subject and the
    401 guard; its `GET /api/auth/session` gains a `roles` field.
  - **`add-prod-apply-approval`**: owns request/approve mechanics; every
    endpoint it adds on the prod-apply path must demand admin per this delta.
  - **`add-machine-credentials`**: issues credentials whose scopes are drawn
    from the permission vocabulary defined here; unknown scopes grant nothing.
  - **`add-develop-preview`**, **`add-ci-event-ingress`**,
    **`add-environment-settings`**, **`add-notification-settings`**: their
    endpoints map onto the declared permission classes (developer for
    previews, admin for ingress management and settings).
  - **`add-audit-log`**: consumes the audit events this change emits.
  - **MCP facade** (`add-mcp-server`): wraps these contracts and must pass
    the caller's identity through the same middleware.
- Contracts untouched: job spec `version: 1`, CLI exit codes, artifact
  layout, transport/location pluggability.
- Out of scope: multi-tenancy (never), SSO policy, approval workflow
  mechanics, audit persistence, role-management UI, permission-aware UI
  affordances (future).