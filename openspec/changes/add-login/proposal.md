# Proposal

## Why

The control plane and its API are completely unauthenticated today —
anything that can reach port 8080 can read run history, trigger jobs, and
rerun applies. `login/auth screens` were explicitly deferred from
`add-control-plane-ui`, which also recorded that per-user dev identity for
UI-triggered runs waits on the user concept that login introduces. It is
also the largest remaining dbt Cloud parity gap (Cloud always authenticates).

## What Changes

- **Login screen** (`/login`), outside the app shell: offers each configured
  method — a **password** form and/or **Sign in with OIDC** — and, when
  nothing is configured, an explicit setup-guidance state instead of a
  broken form.
- **Password method**: operator-managed account configuration holding only
  one-way verifiers (PBKDF2, stdlib `hashlib`); compose ships a documented
  local-dev default mirroring the existing `OFFTAKE_AIRFLOW_API_PASSWORD`
  precedent so the 5-minute acceptance still holds. Failed attempts are
  throttled; errors are deliberately generic (no account enumeration).
- **OIDC method**: generic discovery + authorization-code flow with PKCE,
  configured entirely by environment variables (issuer, client id/secret,
  scopes) — works with Keycloak, Okta, Google, Azure AD without
  provider-specific code.
- **Sessions**: server-side session token in an `HttpOnly` cookie, explicit
  logout, expiry; `GET /api/auth/session` exposes the authenticated
  identity and method (the seam future per-user dev identity builds on).
- **Enforcement**: every `/api/*` route except health and the auth routes
  returns the standard 401 error envelope without a session; the SPA
  redirects unauthenticated deep links to `/login`.

**BREAKING**: unauthenticated access to the UI and API stops working;
deployments must configure a method (install docs + compose default cover
the local case) before upgrading.

### Capabilities

#### New Capabilities

- `login` — authentication via password or OIDC, session lifecycle,
  logout, and enforcement across UI and API.

#### Modified Capabilities

- none. `app-shell` (nav areas) and `run-monitoring` (screens) are
  unchanged — the login screen lives outside the shell.

### Impact

- Affected code: `src/offtake/webapi.py` (auth middleware + auth routes),
  new session/account modules, `web/` (LoginScreen, router guard, logout),
  `docker-compose.yml` + `install.md` (config), `docs/ui.md`, new
  `docs/authentication.md`, tests.
- **Rule amendment (flagged, not silent)**: ID-token signature verification
  is impossible with the standard library — design D4 adds **PyJWT** as a
  second runtime dependency, amending the "only runtime dep is PyYAML" line
  in `AGENTS.md` in the same change.
- Contracts untouched: job spec `version: 1`, CLI exit codes, D7 layout.
- Unlocks (separate future changes): per-user dev identity for
  UI-triggered runs (session subject → `dev-<user>`).
- Out of scope: roles/RBAC, user-management UI, MFA, password reset flows,
  API tokens for headless CI (CI uses the CLI contract, no session).
