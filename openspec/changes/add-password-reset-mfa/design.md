# Design

## Context

- Password sign-in lives in `src/offtake/auth.py`: verifier lines
  `<user>:pbkdf2_sha256$…` from `OFFTAKE_AUTH_USERS` / `OFFTAKE_USERS_FILE`
  (`auth.py:131-193`, strict parser — anything else is skipped), an
  in-memory attempt throttle keyed `(client, username)` with limit 5 /
  cool-down 60 s (`auth.py:22-23,116-128`), and in-memory sessions with an
  absolute TTL (`auth.py:16,33-35`). `POST /api/auth/login`
  (`src/offtake/webapi/auth.py:28-46`) answers 400 / 401
  `invalid_credentials` / 429 `throttled`; `GET /api/auth/methods`
  (`src/offtake/webapi/auth_routes.py:75-81`) exposes presence booleans
  only. The whole `/api/auth/*` namespace is guard-exempt and
  self-authenticating (`src/offtake/webapi/guard.py:31`,
  `webapi/auth.py:304`); non-exempt routes declare a permission or fall
  to the fail-closed admin default (`webapi/auth.py:302-332`,
  `openspec/specs/authorization/spec.md:139-146`).
- Mail: a direct-SMTP send path already exists in the control plane —
  `src/offtake/alerts.py:130-163` speaks `AIRFLOW__SMTP__*` with stdlib
  `smtplib` for notification test sends, and `docs/alerting.md:46-47`
  documents the ui-api service using it outside the run path. **But no
  per-user email address exists anywhere**: accounts are bare verifier
  lines, and the only stored address is the global alert recipient
  `OFFTAKE_ALERT_EMAIL` (`docs/alerting.md:22`).
- `add-login` explicitly deferred both features
  (`openspec/changes/archive/2026-12-30-add-login/proposal.md:63`).
- Deployment: single control-plane process, admin bootstrap
  (`openspec/specs/authorization/spec.md:229`), roles
  viewer/developer/admin, OIDC optional (`docs/authentication.md`).

## Goals / Non-Goals

**Goals:**

- Self-service and admin-mediated password reset with no account
  enumeration, single-use short-lived tokens, and session revocation on
  completion.
- TOTP second factor on the password path only, dependency-free, with
  recovery and admin lockout escape; OIDC sessions untouched.
- Preserve every ratified `login` requirement, the HTTP codes/envelopes,
  the throttle, and session TTL — the delta is ADDED-only.

**Non-Goals:**

- User-management UI / account CRUD (still deferred from `add-login`).
- Self-service password *change* while signed in (reset covers the
  lockout; a change flow can reuse the verifier-override store later).
- QR-code image generation for enrollment (server-side would need a
  dependency; the enrollment screen shows the `otpauth://` URI and base32
  secret, which every authenticator app can import manually). Client-side
  QR rendering is a possible follow-up.
- Re-authentication prompts inside an existing session, and step-up MFA
  for sensitive actions — this change gates sign-in only.
- Email for OIDC-only accounts (they have no local password to reset).

## Decisions

### D1 — Reset mechanism: email delivery over the existing SMTP transport, admin-issued link as the always-available fallback

**Fork recorded as required by the work item.** (a) *Email-based
self-service*: the SMTP transport exists and is reusable verbatim
(`alerts.py:130-163` already sends from ui-api with stdlib `smtplib`), so
`POST /api/auth/password-reset/request` emails a link when possible — but
transport alone is insufficient because **no per-user address exists**;
the design must add an address source (D2). (b) *Admin-issued only*: zero
new config and fits the admin-bootstrap deployment, but leaves every
non-admin locked out until an admin notices a request, and serializes
recovery through a human. **Chosen: both, sharing one token store and one
confirm endpoint.** Email is the primary self-service path when an
address and SMTP host are configured; the admin route
(`POST /api/admin/password-resets`, response carries the one-time link)
always works, including deployments with no mail at all. The login
screen's recovery entry shows the form when email delivery is configured
and "contact an administrator" guidance otherwise — a deployment-level
flag, so it never enumerates accounts.

*Alternative rejected*: routing reset mail through `OFFTAKE_ALERT_EMAIL`
— it is a single shared alert recipient (`docs/alerting.md:22`), not the
user's mailbox; sending password links there would leak them.

### D2 — Address source: a separate optional username→address mapping

Addresses come from `OFFTAKE_USER_EMAILS` (JSON object) and/or
`OFFTAKE_USER_EMAILS_FILE` (one `username:address` per line), mirroring
the existing `OFFTAKE_AUTH_USERS` / `OFFTAKE_USERS_FILE` duality.
**Not** an extension of the verifier line: the ratified requirement pins
local password configuration to verifiers only
(`openspec/specs/login/spec.md` — "Accounts store only password
verifiers") and the parser is deliberately strict
(`auth.py:131-145`). A missing entry simply means email delivery is
unavailable for that account; the request still returns the generic
response and the admin fallback covers the user.

### D3 — New verifiers live in a durable runtime override store, not write-back

A completed reset writes the new PBKDF2 verifier to
`.offtake/passwords.json` (`OFFTAKE_PASSWORDS_FILE`), following the
`.offtake/roles.json` state-dir precedent (`rbac.py:26-27,90-94`);
`verify_password` consults overrides first, then configured lines.

*Alternatives rejected*: (a) rewriting `OFFTAKE_USERS_FILE` — the file is
operator-owned and frequently a read-only Kubernetes mount
(`docs/kubernetes.md:209`), and mutating config behind the operator's
back is hostile; (b) relying on write-back for env-provided accounts —
`OFFTAKE_AUTH_USERS` cannot change in a running process, and with the
current file-then-env merge (`auth.py:174-193`) an env line would even
shadow a rewritten file line. The override store works uniformly for
env-only, file-only, and mixed deployments, and gives reset the same
durability guarantee roles already have.

### D4 — Reset tokens and login challenges are process-local; MFA state is durable

Reset tokens/challenges live in an in-memory map like sessions
(`auth.py:33-35`); `docs/authentication.md` already documents that a
restart signs everyone out, so a restart invalidating pending links is
the same posture (admin re-issues, user re-requests). TOTP enrollment,
secret, last-accepted period, and hashed recovery codes live in
`.offtake/mfa.json` (`OFFTAKE_MFA_FILE`): **enrollment must survive
restarts** — silently dropping it would downgrade security without
anyone noticing. A malformed MFA store fails closed: password sign-in is
refused with a setup-guidance error until fixed, never treated as
"unenrolled".

### D5 — TOTP with the standard library; no AGENTS.md amendment

RFC 6238/4226 (HMAC-SHA1, 30 s, 6 digits) is `hmac` + `hashlib` +
`base64.b32encode/decode` + `time` + `struct` + `secrets` — all stdlib.
The closed runtime-dependency list in `AGENTS.md` (lines 102-114) is
**not amended**; email uses `smtplib`, already imported by
`alerts.py:19`. Recovery codes and token digests use SHA-256 (inputs are
high-entropy; no KDF needed); passwords keep PBKDF2 at the documented
work factor (`docs/authentication.md`).

### D6 — Challenge flow instead of a second login field

Correct password on an enrolled account returns the existing 401
envelope shape with code `mfa_required` and a single-use challenge
(5-minute TTL, bound to the subject); `POST /api/auth/mfa/verify`
exchanges challenge + code for the normal session cookie.
*Alternatives rejected*: (a) an `otp` field on the login body — forces
re-typing the password after a typo'd code, and the UI cannot know
whether to render the field without an enrollment hint anyway;
(b) a "partial session" pre-auth cookie — two session-like states to
guard, larger attack surface for marginal gain. The enrollment hint
appears only *after* a correct password, so enumeration resistance is
preserved; wrong passwords behave byte-identically to today
(`webapi/auth.py:39-46`). OIDC sessions never enter this path — MFA for
them is the IdP's job, per the ratified OIDC requirement.

### D7 — Throttle keys

Existing `(client, username)` key and semantics are untouched for
password sign-in and reused for `mfa/verify` failures (an attacker
without the password cannot bypass the cooldown, and code brute force is
bounded by 5 tries/60 s). New key namespaces follow the established
pattern of symbolic subjects (`(client, "device-request")`,
`webapi/auth.py:77,258`): `(client, "password-reset")` for requests and
`(client, "password-reset-confirm")` for confirmations — deliberately
separate from the login key so reset-request spam cannot lock a victim
out of sign-in. A valid challenge also clears nothing in the login key:
cooldowns still apply "regardless of credentials", as ratified.

### D8 — Admin routes declare `admin` explicitly

`POST /api/admin/password-resets` and `DELETE /api/admin/mfa/{subject}`
get an explicit `"admin"` entry in `declared_permission`
(`webapi/auth.py:302+`), mirroring how `add-audit-log` chose explicit
declaration over the fail-closed default (`webapi/auth.py:309-314`).
The fail-closed default would already pin them to admin
(`authorization/spec.md:139-146`), so no `authorization` delta is
needed; both decisions audit through the existing guard emission.

### D9 — Enrollment lifecycle

Enroll (`POST /api/auth/mfa/enroll`) requires the session **plus** the
account password (a stolen session must not be able to lock out the real
user); it returns a pending 160-bit secret + `otpauth://` URI and is
inactive until `POST /api/auth/mfa/confirm` verifies one real code —
which also proves the clock works before lockout risk begins.
Activation issues 10 one-time recovery codes (shown exactly once,
stored as SHA-256 digests); regeneration replaces the whole set.
Removal (`DELETE /api/auth/mfa`) needs password + valid code/recovery
code; admin removal needs only the admin role — that is the escape hatch
when authenticator and codes are both lost. Last-accepted period is
persisted per subject, so replay protection also survives restarts.

### D10 — Audit

Five additive actions (`auth.password-reset.request|issue|complete`,
`auth.mfa.enroll|unenroll`) pinned to this change in
`src/offtake/schemas/audit-event.v1.json` (its own header says "adding
one is an additive enum edit pinned to its owning change"). A failed
TOTP/recovery-code verification is a rejected sign-in and is already
covered by the ratified `auth.login` requirement
(`openspec/specs/audit/spec.md:47-66`); the `mfa_required` response is
neither success nor failure and emits no login event.

## Risks / Trade-offs

- [Timing side channel on the request endpoint: sending mail inside the
  handler makes "known account" responses slower] → the response body
  and status are identical regardless; delivery is best-effort with
  failures logged and never altering the response (the `alerts.py`
  precedent, `docs/alerting.md:14-15`). Residual timing is accepted and
  noted; if it ever matters, the send moves to a fire-and-forget worker.
- [`mfa_required` discloses that an account exists and is enrolled] →
  disclosed only to a caller who just proved the password; wrong
  passwords stay byte-identical to the unenrolled case (spec scenario
  "Wrong password stays generic").
- [MFA secret and reset overrides stored as readable JSON in the state
  dir] → same posture as `.offtake/roles.json` and the existing
  secrets handling; file permissions follow whatever writes the roles
  file. Accepted risk for a self-hosted single-host deployment.
- [In-memory tokens die on restart] → same restart posture as sessions;
  recovery is re-request/re-issue (D4).
- [Address mapping drifts from reality (stale/wrong address sends a
  reset link to a stranger)] → the link is useless without the token
  being the *only* credential it grants… it does grant password change,
  so mapping must be operator-maintained trust; admin fallback covers
  missed mail; mappings contain no secret material.
- [Single MFA store corruption could either lock out all password
  users or silently disable second factors] → fail closed with an
  operator-visible error (D4): availability yields to security.
- [Sibling changes touch adjacent state: `add-durable-control-plane-state`
  and `add-ha-control-plane` may move session storage out of process
  memory] → reset tokens/challenges are a thin store behind the same
  seam; if that change lands first, move tokens with it rather than
  forking a second storage model. No conflicting requirement is asserted
  on their artifacts from this change.

## Migration Plan

Deploy is additive: no configuration → no new endpoints exposed beyond
the generic request/confirm pair, no behavior change for existing
accounts until someone enrolls or requests a reset. Rollout order:
schema enum edit first (events validate at emission), then backend, then
UI. Operators wanting email reset set `AIRFLOW__SMTP__SMTP_HOST` (already
documented for alerts) plus the address mapping. Rollback: revert the
release; `.offtake/passwords.json` and `.offtake/mfa.json` are inert once
the code is gone, and sessions already die with the process.

## Open Questions

None — mechanism, storage, flow, and dependency posture are all decided
above; nothing here changes the specs or the task breakdown if answered
later.
