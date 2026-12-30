# Tasks

## 1. Credential store and issuance core

- [x] 1.1 Create the credential store module (JSON file at
  `OFFTAKE_CREDENTIALS_FILE`, default `$OFFTAKE_PROJECT_DIR/.offtake/
  credentials.json`): issue (`otk_<id>_<secret>`, `sha256(secret)`
  stored, metadata + optional `expires_at`), list, revoke, rotate,
  validate-by-id with `hmac.compare_digest`, atomic temp+rename writes,
  mtime-based reload — verify with unit tests covering issue→validate,
  hash-only storage (no plaintext token on disk), revoke invalidates
  immediately, rotate keeps id/name/scopes while the old token 401s, and
  expired entries validate as invalid.
- [x] 1.2 Add the extensible scope registry with the initial mapping
  (`ci:run`/`agent:write` → trigger routes, `artifacts:read`/`agent:read`
  → read routes, `artifacts:write` reserved), fail-closed for unmapped
  routes — verify a registry test asserts every route in `_route` is
  either exempt or mapped, so a new route without an entry fails loudly.
- [x] 1.3 Add the `offtake credentials issue|list|revoke|rotate`
  subcommands wired to the store module, token printed only on
  issue/rotate stdout — verify with CLI tests: exit 0 on success, exit 2
  on missing store/unknown id/unknown scope, no token in `list` output,
  scope names limited to the registry from task 1.2.
- [x] 1.4 Document the credential store and CLI in `docs/ci.md`
  (bootstrap section) — verify the documented commands run as written
  against a temp `OFFTAKE_CREDENTIALS_FILE`.

## 2. Bearer validation and scope enforcement in ui-api

- [x] 2.1 Add the bearer branch to `webapi.py`'s auth guard on top of
  `add-login`'s session guard (guard runs inside `route_request`, which
  gains a `headers` parameter from `ApiHandler`; store and clock
  injected) — verify with `route_request`-level tests: valid token
  passes, unknown/malformed/expired/revoked token returns the 401
  envelope with code `unauthorized`, `Authorization: Basic ...` returns
  401, a session cookie with no Authorization header still passes, and
  exempt routes (`GET /api/health`, `/api/auth/*`) stay unauthenticated.
- [x] 2.2 Enforce 403 with code `insufficient_scope` for a valid
  credential missing the route's scope, and fail closed for protected
  routes with no registry entry (session requests unaffected) — verify
  with tests: `ci:run`-only token gets 200 on
  `POST /api/jobs/{name}/run` and 403 on `GET /api/runs`; an unmapped
  route 403s every bearer token.
- [x] 2.3 Consume the scope registry (task 1.2) in the guard: a valid
  credential satisfies a route only through its mapped acceptable
  scopes — verify with tests that trigger routes accept `ci:run` or
  `agent:write`, read routes accept `artifacts:read` or `agent:read`,
  and `artifacts:write` is issueable while mapped to no route yet.

## 3. Effective authority (scopes ∩ roles)

- [x] 3.1 Store a `subject` on each credential (default = credential
  name) and compute effective scopes as stored ∩ the scopes granted by
  add-rbac's fresh identity→roles resolution for that subject on each
  request — verify with tests: narrowing the subject's roles immediately
  403s routes outside the new grant while the token stays valid, and a
  credential narrower than its roles grants only its own scopes (use
  add-rbac's test helpers; no role names defined in this change).
- [x] 3.2 Register bearer credentials as an authenticated principal
  type with add-rbac's identity resolution (identity = credential
  subject, fresh per request, no re-login) — verify: an integration test
  shows a role change applying to the next request with the same token.

## 4. Admin issuance API

- [x] 4.1 Add `GET/POST /api/credentials`,
  `POST /api/credentials/{id}/revoke`, `POST /api/credentials/{id}/rotate`
  to `webapi.py` using the store module (issue/rotate return the token
  exactly once; list returns metadata only) — verify with
  `route_request` tests for response shapes and that list responses
  contain no token value.
- [x] 4.2 Gate all four routes to the admin role through add-rbac's
  role gate (roles defined there, not here) — verify: a non-admin
  authenticated identity gets the 403 envelope and no credential is
  created; an unauthenticated request gets 401.

## 5. OIDC workload-identity exchange (optional path)

- [x] 5.1 Implement `POST /api/auth/workload-token`: discovery +
  JWKS fetch through an injectable stdlib-`urllib` fetcher, PyJWT
  validation (`iss`/`aud`/`exp`), scopes = claim-mapped ∩ allowed
  (`OFFTAKE_WORKLOAD_OIDC_*` env per design D6), then a normal store
  entry (subject from `sub`, TTL default 24h) — verify with a local
  stubbed discovery/JWKS server only (no network): valid token returns a
  stored credential usable on the API, wrong audience/issuer or bad
  signature gets the 401 envelope, unconfigured issuer gets 401, and the
  created credential is revocable like a static one.
- [x] 5.2 Reuse add-login's failed-attempt throttle on the exchange
  endpoint — verify: repeated invalid presentations are blocked for the
  cool-down regardless of payload.

## 6. Headless/CI wiring and trust-path cleanup

- [x] 6.1 Wire `OFFTAKE_TOKEN` into the client path: the shared HTTP
  helper used by programmatic clients sends
  `Authorization: Bearer $OFFTAKE_TOKEN` — verify with a unit test that
  the header is built from the env var and that an unset variable
  produces no credential (resulting 401 covered by task 2.1 tests).
- [x] 6.2 Update `pipelines/reference-ci.sh` and `docs/ci.md` to
  document and export `OFFTAKE_TOKEN` as the sole programmatic
  credential (issuing one via the compose bootstrap), with a worked
  authenticated `POST /api/jobs/{name}/run` example — verify the
  example runs as written against a local stack with a real token and
  returns 401 without one.
- [x] 6.3 Update `docker-compose.yml` (credentials store env + mount
  for `ui-api`, comment marking `OFFTAKE_AIRFLOW_API_PASSWORD` as
  server-side only) and the env tables in `docs/architecture.md`,
  `docs/install.md`, `docs/ui.md` accordingly — verify
  `docker compose config -q` passes and no docs text presents the
  Airflow password as a client credential.

## 7. Integration verification

- [x] 7.1 Run the full spec-scenario matrix for `machine-identity`
  (every requirement's scenarios in the delta) plus the existing
  `webapi` and CLI suites — verify `pytest` passes with no regressions
  in exit-code or envelope contracts.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied; reconcile the add-login `login` spec's "without a valid
  session" wording with this change's session-or-bearer guard at sync
  time.