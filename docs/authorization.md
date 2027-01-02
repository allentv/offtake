# Authorization

Who may call which API. Stack topology: [architecture.md](architecture.md);
per-endpoint permission column: [ui.md](ui.md); sign-in:
[authentication.md](authentication.md).

## Roles

Three roles, held server-side and keyed by the authenticated subject — the
session subject from sign-in, or the credential subject of a machine
identity. Single-tenant: no tenant scoping exists anywhere.

| Role | Permissions |
|---|---|
| `viewer` | `read` — every read endpoint (jobs, runs, lineage, catalog, freshness, artifacts) |
| `developer` | viewer + `run-dev` — trigger/rerun non-apply runs, [develop previews](develop.md) |
| `admin` | developer + `prod-apply`, `credentials`, `settings`, `event-ingress`, `roles` |

Roles are cumulative (`admin` ⊇ `developer` ⊇ `viewer`), so a subject holds
exactly one role. Every request resolves identity → role → permission
**fresh from server state**; no role, permission, or claim rides in the
session cookie or any token. A promotion or revocation therefore takes
effect on the subject's very next request, with no re-login — and applies to
already-valid sessions and machine credentials alike.

## The fail-closed rules

Two of them, enforced in this order by the control-plane guard
(`offtake.webapi.guard`, on every request `route_request` dispatches):

1. **401 before 403.** No valid session → the login guard's 401 envelope,
   before authorization runs. A 403 is only ever produced for an
   identity that was actually authenticated.
2. **Undeclared routes demand admin.** Each route's permission comes from a
   static method+path table (the full column lives in
   [ui.md](ui.md#routes-behind-the-proxy)). A route with no declared
   permission — today or added by some future change — is authorized as if
   it required the `admin` permission, so a new endpoint is never
   accidentally wide open. That permission is held by the `admin` role only
   and sits outside the scopeable vocabulary below, so a machine credential
   can never carry it either. `GET /api/health`, `GET /api/version`, and
   the `/api/auth/*` routes are exempt: they skip authorization entirely
   and keep only the authentication their own specs demand.

A denial is HTTP 403 with the uniform envelope
(`{"error": {"code": "forbidden", "message": …}}`) and executes **no**
side effect of the called endpoint — a rejected trigger queues no run.

While no roles are configured — an empty role store with no bootstrap
matching the signed-in subject — every permission-gated request is 403.
There is no state in which an unconfigured deployment silently grants broad
access; health, version, and the auth routes keep working, so such a
deployment stays operable and diagnosable (the session endpoint reports the
identity and its empty `roles`).

## First boot: `OFFTAKE_BOOTSTRAP_ADMINS`

On startup, **only when the role store is empty**, the comma-separated
subjects named in `OFFTAKE_BOOTSTRAP_ADMINS` are recorded with the `admin`
role (compose defaults it to the documented local-dev account `offtake`,
preserving the 5-minute acceptance: dev login → admin → everything works).
When the store is non-empty the variable confers nothing, so a role revoked
through the API cannot silently return on restart. There is no implicit
admin: any other subject starts with no role.

The store itself derives from the artifact store root: it lives at
`<root>/control-plane/roles.json`, a filesystem path or an `s3://` prefix
exactly like the artifacts ([architecture.md](architecture.md)), so a
restarted or rescheduled control plane resolves the same assignments and
every request reads the store fresh. `OFFTAKE_ROLES_FILE` overrides the
location explicitly — a path or an `s3://` URI, the legacy form kept for
operators who need it; a pre-existing file at the old default is copied
into the store once at boot, only when the store key is absent. The store
is plain JSON `{subject: role}` — hand edits take effect on the next
request. An unreadable or corrupt store reads as an empty store (fail
closed, logged); an *unreachable* store fails closed differently — the
request is rejected with the `503 store_unavailable` envelope and nothing
is authorized on the strength of a read that did not succeed. Lockout
recovery (a non-empty store with no admin) = fix the store, or clear it
and restart with the bootstrap var; the day-to-day path is blocked by the
last-admin guard below.

## Machine credentials

A machine identity's effective permissions are the intersection

```
permissions(role) ∩ permissions(scopes)
```

with scopes drawn from the same vocabulary the roles use: `read`,
`run-dev`, `prod-apply`, `credentials`, `settings`, `event-ingress`,
`roles`. A scope value outside that vocabulary grants nothing; a credential
with no scopes — or a subject with no role — has no effective permissions.
Role changes apply to the credential's next request under the same freshness
rule as human sessions. Issuance and validation belong to
`add-machine-credentials`; the intersection is computed once, in the same
guard every request passes through.

## The prod-apply path

Every route that executes or authorizes a prod apply demands `admin`: today
that is `POST /api/jobs/{name}/run` for an `apply: true` job and rerun of
an apply run (the guard admits the trigger as `run-dev`, and the loaded
job spec's `apply` flag refines it to `prod-apply` before any orchestrator
call). Once `add-prod-apply-approval` lands, every endpoint it adds on that
path demands admin as well — this change pins only the role, not the
request/approve workflow. The develop-preview routes
(`POST /api/develop/*` — [develop.md](develop.md)) map to `run-dev`;
credential issue/revoke to `credentials`, settings to `settings`, and CI
event-ingress management to `event-ingress` — all admin-held.

## Role management API

Admin-only, API only (no UI in this delta):

| Route | Behavior |
|---|---|
| `GET /api/roles` | every `{subject, role}` assignment |
| `PUT /api/roles/{subject}` | set the subject's role (`{"role": …}`) |
| `DELETE /api/roles/{subject}` | revoke the subject's assignment (404 when it holds none) |

Rejections leave the store untouched: an unknown role name is 400
`bad_request`; any operation that would remove the last remaining `admin`
is 409 `conflict`, so the deployment can always be administered through the
API.

## Audit events

Every 403 denial (subject, required permission, route, decision — plus
`actor_kind: "machine"` when the principal is a machine credential rather
than a session) and every successful role mutation (actor, target, old,
new) is published to an in-process event seam (`emit_auth_event`) —
emission only. Persistence, format, and retention belong to
`add-audit-log`: registering the storage sink (catalog events
`authz.denied`, `role.assign`, `role.revoke` in the append-only trail) is
a named follow-up, and until then events go to the process log.