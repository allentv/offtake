# Design

## Context

`webapi.py` is a stdlib `ThreadingHTTPServer` whose `route_request` is a
pure, in-process-testable function; `ApiHandler` serializes JSON (one
special response type already exists: `ArtifactPayload`). Caddy proxies
`/` → SPA and `/api/*` → `ui-api` unchanged. The SPA uses data routers with
`useApi`/`ApiError` from the JSON envelope. There is no session, user, or
credential concept anywhere. Compose already ships a documented default
credential for Airflow's REST user (`OFFTAKE_AIRFLOW_API_PASSWORD`,
default `offtake`) — the precedent for a local-dev default.

## Goals / Non-Goals

**Goals:**

- One enforcement point for both UI and API, testable without sockets.
- Password and generic OIDC methods behind one session abstraction.
- Preserve the 5-minute fresh-clone acceptance via a documented dev default.

**Non-Goals:** RBAC/roles, user-management UI, MFA, password reset, API
tokens, protecting `/airflow` (Airflow has its own auth), multi-instance
session sharing (single `ui-api` process today).

## Decisions

**D1 — Enforcement lives in `webapi.route_request`, not Caddy.** An auth
guard wraps dispatch: exempt `GET /api/health`, `GET /api/version`
(pre-grant pin for `add-dev-proxy`'s doctor), and `/api/auth/*`, else
require a valid session or raise the 401 envelope. The SPA redirects on
401. *Alternative:* Caddy `forward_auth` — would put session state in two
places and still leave the API needing its own check; rejected.

**D2 — Server-side sessions, in-memory.** `secrets.token_urlsafe` token →
`{subject, method, expires}`; cookie is `HttpOnly; SameSite=Lax; Path=/`
with an absolute TTL (`OFFTAKE_SESSION_TTL`, default 24h); logout deletes
the entry. *Alternative:* stateless signed cookie — cannot satisfy the
revocation requirement. Accepted trade-off: a `ui-api` restart logs
everyone out; process-local state matches the single-process server.

**D3 — Password accounts as verifier lines.** Config via
`OFFTAKE_USERS_FILE` (file of `user:pbkdf2_sha256$iterations$salt$hash`
lines) or `OFFTAKE_AUTH_USERS` (same lines, env) — hashing/verification
with stdlib `hashlib.pbkdf2_hmac` + `hmac.compare_digest`. The compose
default sets `OFFTAKE_AUTH_USERS` to a **verifier** for the documented dev
password — satisfying the no-plaintext spec while mirroring the Airflow
default-credential precedent. In-memory failed-attempt limiter
(per ip+user, cool-down) guards the login route.

**D4 — Generic OIDC, hand-rolled core + PyJWT.** Discovery document →
authorization-code + PKCE (256-bit verifier, `S256`) → token exchange via
stdlib `urllib`; ID token validated with **PyJWT** (RS256 signature,
`iss`/`aud`/`exp`/`nonce`). *Alternatives:* claims-only validation —
rejected, not OIDC conformance; `authlib` — heavier than the single small
dep this needs. **This amends the stdlib-first rule in `AGENTS.md`** —
called out in the proposal and done explicitly as a task, never silently.

**D5 — `ApiHandler` gains two response shapes** alongside
`ArtifactPayload`: a redirect (302 + `Location`, for OIDC start/callback)
and `Set-Cookie` on any JSON response — same minimal-extension pattern the
artifact download established.

**D6 — The login screen sits outside the app shell.** Its own router root
(not nested under `App`): no nav, no breadcrumb; after success → redirect
to the deep link that triggered login, else `/jobs`.

**D7 — `GET /api/auth/session`** returns `{subject, method}` (401
envelope otherwise) — the identity seam the future per-user dev-identity
change maps onto `dev-<user>`.

## Risks / Trade-offs

- [Hand-rolled OIDC drifts from spec] → drive everything from the
  provider's discovery document; test against a stubbed provider (no
  network); no provider-specific branches.
- [New dependency breaks the stated rule] → explicit `AGENTS.md` amendment
  in the same change; PyJWT is the smallest complete option.
- [In-memory throttle/session state] → resets on restart are acceptable
  (fail-open after restart, documented); no shared store needed for one
  process.
- [Dev default credential in compose] → documented, verifier-only, same
  posture as the Airflow default; production override called out in
  `install.md`.

## Migration Plan

Additive endpoints + guard; the BREAKING part (401s appear) is offset by
the compose default verifier — existing `docker compose up` flows keep
working with the documented dev login. Rollback = revert.

## Open Questions

None.
