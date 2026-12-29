# Tasks

## 1. Auth core (sessions, guard, password)

- [ ] 1.1 Add the in-memory session store and the auth guard in
  `webapi.route_request` (exempt health + `/api/auth/*`, 401 envelope
  elsewhere), plus `GET /api/auth/session`, `POST /api/auth/login`,
  `POST /api/auth/logout` with the failed-attempt limiter, and the
  `ApiHandler` cookie support (design D2/D5). Tests in
  `tests/test_webapi_auth.py`: unauthenticated 401 on a protected route,
  login → session → introspection names subject/method, logout revokes,
  expiry, throttle blocks after repeated failures, generic wrong-password
  error. Verify: `uv run pytest tests/test_webapi_auth.py -q`
- [ ] 1.2 Implement account loading from `OFFTAKE_USERS_FILE` /
  `OFFTAKE_AUTH_USERS` verifier lines (PBKDF2 + `compare_digest`,
  design D3), and set the compose default verifier line for the documented
  local-dev account in `docker-compose.yml`. Tests cover valid/invalid
  credentials, verifier-only parsing, and rejection of malformed lines.
  Verify: `uv run pytest tests/test_webapi_auth.py -q && docker compose config -q`

## 2. OIDC method

- [ ] 2.1 Implement `/api/auth/oidc/start` and `/api/auth/oidc/callback`
  (discovery, PKCE, token exchange, PyJWT validation — design D4),
  including the redirect response shape in `ApiHandler`; add **PyJWT** to
  the runtime deps and amend the stdlib-first line in `AGENTS.md` in the
  same change. Tests stub the provider (no network): successful round trip
  establishes a session, error/failed-validation callback lands without a
  session. Verify: `uv run pytest tests/test_webapi_auth.py -q && uv run ruff check`

## 3. Login screen and enforcement in the SPA

- [ ] 3.1 Build `web/src/features/auth/` — `LoginScreen` (per configured
  method from `GET /api/auth/session`-adjacent config state, generic
  errors, throttle message), the `/login` route outside the app shell, a
  router guard sending unauthenticated deep links to `/login`, and a
  logout control showing the session subject — per react-conventions.
  Vitest: method visibility, wrong-password error, guard redirect, logout.
  Verify: `cd web && mise exec -- pnpm exec vitest run src/features/auth`
- [ ] 3.2 Document everything: new `docs/authentication.md` (both methods,
  env vars, dev default, session TTL), `docs/ui.md` (login screen +
  `/api/auth/*` endpoints), `install.md` env table. Verify: documented
  commands/vars match `--help` and compose env.

## 4. Integration check

- [ ] 4.1 Full gate green after the last change: `mise run check` plus the
  web gates (`cd web && mise exec -- pnpm install --frozen-lockfile &&
  mise exec -- pnpm test && mise exec -- pnpm build`), and
  `docker compose config -q`.

## Workflow follow-up

- Archive after review; per-user dev identity for UI-triggered runs is a
  separate follow-up change consuming `GET /api/auth/session`.
