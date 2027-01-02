# Proposal

## Why

The control plane can lock operators out and offers no second factor:
`add-login` explicitly deferred both — "Out of scope: roles/RBAC,
user-management UI, MFA, password reset flows"
(`openspec/changes/archive/2026-12-30-add-login/proposal.md:63`) — so today
a forgotten password means hand-editing verifier lines
(`docs/authentication.md`), and a password-only deployment is one phished
credential away from full control-plane access.

## What Changes

- **Password reset for local accounts**: a self-service reset request that
  always returns one generic response (no account enumeration), a
  single-use, short-lived, digest-stored reset link delivered by email over
  the already-present SMTP transport (`src/offtake/alerts.py` test-send
  path, `AIRFLOW__SMTP__*`), and an admin-issued reset link as the
  always-available fallback for deployments with no mail configured.
- **Completed reset** replaces the account's password verifier so the new
  password takes effect immediately, revokes every existing session for
  that subject, and stores only verifiers and token digests.
- **TOTP second factor** for the password path — RFC 6238/4226 codes
  (HMAC-SHA1, 30 s, 6 digits) verifiable with stdlib `hmac`, `base32`,
  `time`: enrollment confirmed by a first valid code, one-time recovery
  codes, ±1-period clock skew, replay prevention, and admin unenrollment
  for authenticator loss. **No new runtime dependency — AGENTS.md's closed
  list is not amended.**
- **Sign-in with an enrolled account** gains a challenge step: correct
  password alone yields the standard 401 envelope with `mfa_required` and a
  single-use challenge instead of a session; a valid code (or unused
  recovery code) establishes the session. Wrong-password behavior, the
  attempt throttle, session TTL, and every ratified `login` requirement
  stay byte-identical — this change is entirely ADDED requirements.
- **OIDC sessions delegate MFA to the IdP**: sessions established through
  the provider are never double-challenged by local TOTP.
- **Audit**: five new catalog actions (`auth.password-reset.*`,
  `auth.mfa.*`) via the established additive enum edit to
  `src/offtake/schemas/audit-event.v1.json`.
- **UI**: login-screen recovery entry and TOTP-code step; an
  account-security screen for enrollment and recovery codes.

## Capabilities

### New Capabilities

(none — both behaviors extend the existing `login` boundary)

### Modified Capabilities

- `login`: adds password-reset requirements (delivery without enumeration,
  token properties, completion effects, admin fallback, screen entry) and
  MFA requirements (second-factor challenge, TOTP verification rules,
  enrollment/recovery); every existing requirement and scenario unchanged.
- `audit`: adds the reset/MFA lifecycle actions to the recorded-event
  catalog (additive `action` enum edit pinned to this change).

## Impact

- **Code**: `src/offtake/auth.py` (verifier overrides), a new reset/MFA
  module (tokens, TOTP, state store), `src/offtake/webapi/auth.py` +
  `auth_routes.py` (challenge, reset, enrollment routes; `/api/auth/*`
  stays guard-exempt and self-authenticating,
  `src/offtake/webapi/guard.py:31`), `src/offtake/schemas/audit-event.v1.json`
  (enum), `web/src/features/auth/*` (login step, recovery, enrollment).
- **State**: durable per-subject secrets under the existing `.offtake/`
  state directory (same precedent as `rbac` roles file); reset tokens
  process-local like sessions.
- **Config/docs**: optional state-file env vars in `docs/install.md` env
  table, `docs/authentication.md`, `docs/ui.md`; SMTP reuse documented —
  no new environment variables for mail.
- **Dependencies**: none added (stdlib `hmac`/`base32`/`smtplib`/`secrets`).
- **Contracts untouched**: existing login HTTP codes and envelopes, the
  attempt throttle, session TTL, the verifier-line format, job spec
  `version: 1`, CLI exit codes.
