# Design

## Context

See proposal.md — Why. Concretely: `webapi.route_request` is a pure,
socket-free function (add-login's D1 puts its auth guard there too — that
change's artifacts are complete but its guard is not yet in
`src/offtake/webapi.py`); `ApiHandler` serializes JSON envelopes;
`orchestrators/airflow.py` already speaks Basic auth to Airflow with
`OFFTAKE_AIRFLOW_API_PASSWORD` (compose default `offtake`) purely as a
server-side proxy secret; `cli.py` has no HTTP client today and no
credential concept exists anywhere. `add-rbac` (in flight) owns
identity→roles, resolved fresh per request; `add-login` owns sessions
and already adds **PyJWT** as a dependency.

## Goals / Non-Goals

**Goals:**

- One validation path: bearer and session credentials decided in the
  same guard, fully testable without sockets.
- File-backed hashed storage bootstrappable from the CLI with zero
  network (baseline works on every runner), OIDC exchange optional on
  top.
- Fail-closed scope enforcement: an unmapped new route never silently
  accepts a bearer credential.

**Non-Goals:** role definitions (add-rbac), human login (add-login),
device-grant UX (add-dev-proxy may reuse the issuance machinery), MCP
facade behavior (add-mcp-server), token scoping of `/airflow` (Airflow's
own auth), multi-instance credential stores (single `ui-api` process).

## Decisions

**D1 — Bearer branch inside the same guard, header injected.**
`route_request` gains a `headers` parameter (from `ApiHandler`); guard
order: exempt routes (`GET /api/health`, `/api/auth/*`) pass → if
`Authorization: Bearer` present, validate machine credential (401 on
failure) then check the route's registry entry against effective scopes
(403 `insufficient_scope`) → else fall through to add-login's session
path → else 401. The store and clock are injected so tests drive
revocation/expiry in-process. *Alternative:* a second middleware ahead
of dispatch — rejected: two enforcement points diverge, and add-login
already established the in-guard pattern.

**D2 — Token format `otk_<id>_<secret>`; store only `sha256(secret)`.**
`secrets.token_urlsafe(32)` secret; 12-char random id. Validation
parses the id, looks the entry up, and `hmac.compare_digest`s the hash —
O(1), constant-time, no plaintext anywhere. Entries hold
`{id, name, subject, scopes, token_hash, created_at, expires_at,
revoked_at, last_used_at}`. **Store**: JSON at
`OFFTAKE_CREDENTIALS_FILE`, default `$OFFTAKE_PROJECT_DIR/.offtake/
credentials.json` (mirrors `default_jobs_file()`); writes are
write-temp-then-rename; the server re-reads on mtime change so a CLI
issuance takes effect without restart. Compose mounts
`./volumes/credentials` at `/var/lib/offtake` and sets the env there
(the project dir is mounted read-only in `ui-api`). *Alternative:*
env-var-embedded tokens (like `OFFTAKE_AUTH_USERS`) — rejected: cannot be
revoked per credential after the process starts.

**D3 — Credential subject; role intersection delegated.** Issuance
takes `--subject` (defaults to the credential name): the entry stores
which identity the credential acts as; validation asks add-rbac to
resolve `subject → roles` fresh, then computes `effective = stored
scopes ∩ scopes granted by those roles`. This change owns only the
intersection and the stored scope set — no role names, no grant table
(sizes add-rbac dependency; tasks sequence this change after it).

**D4 — Extensible scope registry, fail-closed.** One module-level
mapping from route family → acceptable scopes (`ci:run`/`agent:write`
for triggers, `artifacts:read`/`agent:read` for reads, `artifacts:write`
reserved for artifact-writing routes as they land). A route with no
registry entry admits no bearer credential (403) — sessions still pass —
so a peer change adding a route must register its scope rather than
inheriting silent access. Consumers register mappings in their own
changes (`add-mcp-server` `agent:*`, CI ingress `ci:run`, approval its
own).

**D5 — Two issuance surfaces over one store module.** API:
`GET/POST /api/credentials`, `POST /api/credentials/{id}/revoke`,
`POST /api/credentials/{id}/rotate`, gated to the admin role through
add-rbac's role gate (registered there, roles not defined here); issue
and rotate return the token once. CLI: `offtake credentials
issue|list|revoke|rotate` reads/writes the store file directly — the
local-operator bootstrap path that avoids needing a token to get a
token (remote admins use the API with their session). Exit codes follow
the existing contract: 0 success, 2 for config/usage failures (missing
store, unknown id, unknown scope); token printed only on issue/rotate
stdout. Both surfaces call the same store/issuance functions — the
machinery `add-dev-proxy` can reuse.

**D6 — OIDC exchange: discovery + PyJWT, injected fetcher.**
`POST /api/auth/workload-token` lives in the auth-exempt namespace but
performs its own validation (and reuses add-login's failed-attempt
throttle). Config: `OFFTAKE_WORKLOAD_OIDC_ISSUER` (enables the
endpoint), `OFFTAKE_WORKLOAD_OIDC_AUDIENCE`,
`OFFTAKE_WORKLOAD_OIDC_SCOPES` (allowed set, default `ci:run,artifacts:read`),
optional `OFFTAKE_WORKLOAD_OIDC_SCOPE_CLAIM` (claim carrying
requested scopes), `OFFTAKE_WORKLOAD_OIDC_TTL` (default `24h`).
Flow: discovery doc → JWKS → PyJWT RS256 validate
`iss`/`aud`/`exp` → scopes = claim-mapped ∩ allowed → create a normal
store entry (subject from `sub`, name `oidc:<sub>`) so validation,
revocation, and storage are identical to static tokens. Discovery/JWKS
fetch goes through an injectable stdlib-`urllib` fetcher; tests point it
at a local stub — no network anywhere in tests. *Alternative:* mint
unhashed stateless exchange tokens — rejected: breaks the "one
validation path, everything revocable" rule.

**D7 — Trust-path statement.** Changes: external clients now
authenticate only via session or bearer (Basic with the Airflow password
is never accepted as client auth — 401); `pipelines/reference-ci.sh`
and `docs/ci.md` wire `OFFTAKE_TOKEN` from the CI secret store and
document it as the sole programmatic credential; env-table docs mark
`OFFTAKE_AIRFLOW_API_PASSWORD` as server-side-only, with the compose
default remaining a documented local-dev value (same posture
add-login accepted for its dev verifier). What remains: ui-api→Airflow
Basic over the compose network, Airflow's own web auth at `/airflow`,
and the default value for fresh-clone acceptance. What does *not* change:
CLI exit codes, job spec, D7 layout, `offtake ci *` needing no API
credential at all (it never calls `ui-api`).

## Risks / Trade-offs

- [File store races between CLI and server] → atomic rename, rare
  writes, single-host scope; last write wins is acceptable here.
- [add-login's spec says 401 "without a valid session"] → its guard and
  mine compose (bearer first, session fallback); wording seam flagged
  for archive-time reconciliation, and this delta pins that session
  requests keep passing.
- [Peer changes add unmapped routes] → fail-closed default makes the
  gap a loud 403 in tests, not silent access.
- [Tokens leaked via CI logs] → revealed once, hash-only store, docs
  tell operators to mask `OFFTAKE_TOKEN`.
- [OIDC exchange drifts across providers] → discovery-only, no
  provider branches, fully stubbed tests; static issuance is unaffected
  if exchange is unused.
- [Subject/role seam with add-rbac unfinished] → D3 keeps every role
  decision in add-rbac; tasks gate the enforcement task on it.

## Migration Plan

Additive on top of add-login's guard (apply after it): land store +
guard branch + CLI → issue a dev credential and wire compose/docs →
API routes + admin gate → exchange endpoint → CI wiring. The BREAKING
part (headless 401s) arrives with add-login's 401s; the mitigation is
the documented compose bootstrap (`docker compose exec ui-api offtake
credentials issue …`) in `docs/ci.md`. Rollback: revert the change; the
guard falls back to add-login's session-only behavior.

## Open Questions

None.

## Implementation notes (decisions pinned while implementing)

These were implied by D1–D7 but not spelled out; recorded here for
archive-time spec reconciliation.

- **D3 realization — effective scopes are computed per route.** For a
  bearer credential: `effective(route) = stored ∩ acceptable_scopes(route)`
  (task 1.2 registry), and the route's `declared_permission` must be in the
  subject's role permissions, resolved fresh per request via
  `rbac.effective_permissions(rbac.Identity(subject))`. Role failures for
  bearer requests surface as 403 `insufficient_scope` (spec-pinned), not
  `forbidden`; role vocabulary never meets delta scopes directly.
- **Vocabulary seam with add-rbac D5.** add-rbac assumed machine
  `Identity.scopes` would carry permission-vocabulary values (`read`,
  `run-dev`, …); this change's scopes (`ci:run`, `agent:*`, `artifacts:*`)
  are a different vocabulary. Reconciliation: delta scopes live only in the
  credential store and the route registry; `Identity.scopes` carries them
  for identity/audit purposes; the bearer branch authorizes via the
  per-route computation above and dispatches without `_require_permission`
  (whose `scopes ∩ PERMISSIONS` would be ∅). The session path and every
  add-rbac contract are untouched. The `authorization` main spec's
  "machine scopes come from the permission vocabulary" wording needs
  reconciliation at sync time (same class of seam as the add-login
  "without a valid session" note in tasks.md).
- **Apply refinement for machines (D1 extension).** The in-route
  `prod-apply` refinement in `_trigger_job`/`_rerun` evaluates a machine
  identity as `rbac.Identity(identity.subject)` (human kind → fresh role
  permissions): the guard already admitted the route via scopes ∩ roles, so
  the refinement's permission demand falls to the subject's roles —
  otherwise delta scopes ∩ `PERMISSIONS` = ∅ would bar every machine from
  triggering apply jobs. Denial stays `403 forbidden`.
- **Registry entry semantics (D4).** `acceptable_scopes` returns
  `frozenset()` for an explicit session-only mapping (settings, roles,
  credential admin routes) and `None` for unmapped — both deny bearer with
  `insufficient_scope`, but only `None` is the fail-closed gap the
  completeness test (static scan of `_route`) guards against.
- **Exchange responses (D6).** Validation failures → 401 `unauthorized`;
  throttle mirrors `_login` exactly → 429 `throttled` with the
  payload-independent key `(client, "workload-token")`; malformed/missing
  token → 400 and does not count toward the cooldown. `aud` is enforced
  only when `OFFTAKE_WORKLOAD_OIDC_AUDIENCE` is set (issuer-only config
  must work per spec); `iss`/`exp`/`sub`/RS256 always enforced.
- **No discovery/JWKS cache in `workload.py`** — deliberate deviation from
  `oidc.py`'s cache: exchanges are rare (CI-frequency) and per-call fetch
  keeps tests isolated.