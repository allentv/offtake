# Tasks

## 1. Login-secrets state and configuration

- [ ] 1.1 Add the durable password-override store (`.offtake/passwords.json`,
      `OFFTAKE_PASSWORDS_FILE`): write a new PBKDF2 verifier on reset,
      read overrides first in `verify_password` ahead of configured lines —
      verify with unit tests covering env-only, file-only, and mixed
      precedence (`uv run pytest tests/test_auth.py -q`).
- [ ] 1.2 Add the durable MFA store (`.offtake/mfa.json`,
      `OFFTAKE_MFA_FILE`): enrolled secret, last-accepted period,
      hashed recovery codes; malformed content fails closed (password
      sign-in refused, never treated as unenrolled) — verify with unit
      tests for round-trip, corruption, and reload-after-restart
      (`uv run pytest tests/test_mfa_store.py -q`).
- [ ] 1.3 Add the address-mapping loader (`OFFTAKE_USER_EMAILS` JSON +
      `OFFTAKE_USER_EMAILS_FILE` lines) and the deployment-level
      "email delivery configured" presence helper — verify with unit
      tests for both sources, malformed input, and the presence flag
      (`uv run pytest tests/test_user_emails.py -q`).

## 2. Password reset

- [ ] 2.1 Add the in-memory reset-token/challenge store: ≥256-bit
      `secrets` tokens held only as SHA-256 digests, configurable TTL
      default 30 min (env documented in task 5.1), single-use consume,
      plus the new throttle key namespaces — verify with unit tests for
      digest-only storage, expiry, double-consume, and expiry cleanup
      (`uv run pytest tests/test_reset_tokens.py -q`).
- [ ] 2.2 Add the reset-email sender reusing `alerts.py`'s SMTP settings
      (`AIRFLOW__SMTP__*`, stdlib `smtplib`): one link mail per request,
      send failure logged as a warning and never altering the response —
      verify with tests mocking `smtplib.SMTP` for success, unconfigured,
      and failure paths (`uv run pytest tests/test_reset_email.py -q`).
- [ ] 2.3 Add `POST /api/auth/password-reset/request` and
      `POST /api/auth/password-reset/confirm`: generic identical
      response for unknown accounts, request and confirm throttling
      (429 envelope), 12-character minimum, verifier override written,
      every session for the subject revoked — verify with handler tests
      asserting response bodies, 400/429 codes, old-password rejection
      and session revocation (`uv run pytest tests/test_webapi_auth.py -q`).
- [ ] 2.4 Add `POST /api/admin/password-resets` with an explicit
      `"admin"` entry in `declared_permission`
      (`src/offtake/webapi/auth.py:302`) issuing a shared-property link —
      verify with tests: developer gets the 403 envelope, admin receives
      a link that completes the same confirm path
      (`uv run pytest tests/test_webapi_auth.py -q`).
- [ ] 2.5 Emit `auth.password-reset.request` / `auth.password-reset.issue`
      / `auth.password-reset.complete` audit events and add the three
      actions to the `action` enum in
      `src/offtake/schemas/audit-event.v1.json` (additive, change-pinned) —
      verify with tests asserting persisted events validate against the
      schema and carry no password/token material
      (`uv run pytest tests/test_audit.py -q`).

## 3. TOTP second factor

- [ ] 3.1 Implement TOTP primitives with stdlib only (`hmac`, `hashlib`,
      `base64`, `time`, `struct`, `secrets`): HMAC-SHA1, 30 s period,
      6 digits, ±1-period skew, last-accepted-period replay rejection —
      verify against RFC 6238 test vectors plus replay/skew unit tests
      (`uv run pytest tests/test_totp.py -q`). No dependency is added;
      `AGENTS.md`'s closed list stays unchanged.
- [ ] 3.2 Wire the sign-in challenge: correct password on an enrolled
      account returns the 401 envelope with `mfa_required` + single-use
      5-minute challenge instead of a session;
      `POST /api/auth/mfa/verify` accepts a valid code or unused
      recovery code (consumed on use) and establishes the session;
      wrong passwords keep the exact `invalid_credentials` behavior and
      verify failures share the `(client, username)` throttle — verify
      with handler tests for each spec scenario including OIDC sessions
      never being challenged (`uv run pytest tests/test_webapi_auth.py -q`).
- [ ] 3.3 Add the self-service lifecycle routes under `/api/auth/mfa`
      (enroll with session + password → pending secret + `otpauth://`
      URI; confirm with one code → activation + 10 one-time recovery
      codes returned once; regenerate codes; remove with password + code)
      and `DELETE /api/admin/mfa/{subject}` for lockout recovery with
      explicit `"admin"` permission — verify with handler tests for the
      refusal cases and the activation flow
      (`uv run pytest tests/test_webapi_auth.py -q`).
- [ ] 3.4 Emit `auth.mfa.enroll` / `auth.mfa.unenroll` audit events
      (self and admin paths) with the enum additions from task 2.5 —
      verify with tests that events name actor and target and contain no
      secret or recovery code (`uv run pytest tests/test_audit.py -q`).

## 4. UI

- [ ] 4.1 Extend the login screen (`web/src/features/auth/LoginScreen.tsx`):
      `mfa_required` handling (challenge code input →
      `POST /api/auth/mfa/verify`) and the password-recovery entry
      driven by the presence-only `passwordReset`/email-delivery flag in
      `GET /api/auth/methods` — verify with
      `cd web && pnpm test -- LoginScreen` covering the code step,
      the form-vs-admin-guidance recovery entry, and unchanged
      wrong-password messaging.
- [ ] 4.2 Add the recovery screen (request form submitting a username
      with the generic response, confirm form carrying the token from
      the link and the new password, errors rendered from the standard
      envelope) and register its route — verify with component tests for
      request success, invalid/expired token, and short-password error
      (`cd web && pnpm test -- RecoveryScreen`).
- [ ] 4.3 Add the account-security screen for enrollment (password
      re-entry, secret/`otpauth://` display, first-code confirmation,
      one-time recovery-code display, removal) registered in
      `web/src/app/router.tsx` — verify with component tests for the
      pending → active states and credential-gated removal
      (`cd web && pnpm test -- SecurityScreen`).

## 5. Documentation

- [ ] 5.1 Update `docs/authentication.md` (reset request/confirm, email
      setup with `AIRFLOW__SMTP__*` + address mapping, admin-issued
      fallback, TOTP enrollment/recovery, challenge behavior, new env
      vars) and the `docs/install.md` env table — verify with
      `mise run docs-build` (dead links fail) and by following the
      documented steps as written.
- [ ] 5.2 Update `docs/ui.md` with the new screens and endpoints and
      cross-link the reset mail note in `docs/alerting.md`'s SMTP
      settings — verify with `mise run docs-build`.

## 6. Integration checks

- [ ] 6.1 Run the full backend gate (`uv run pytest`) including the
      500-line file budget (`tests/test_file_lengths.py`) and confirm
      every new module stays under budget; fix any split needed.
- [ ] 6.2 Run `cd web && pnpm test && pnpm build` and confirm the login
      contract end-to-end: existing login/logout/session tests unchanged
      and passing alongside the new flows.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied (`openspec archive add-password-reset-mfa --yes`), then
  `openspec validate --specs`.
