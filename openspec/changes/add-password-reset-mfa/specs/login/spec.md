# Spec Delta

## ADDED Requirements

### Requirement: A reset request never reveals whether an account exists

The system SHALL accept a password-reset request for any submitted
username and return one generic success response whether or not an
account matches; for a matching account with a configured address it SHALL
send exactly one reset link by email when a mail transport is configured,
and SHALL rate-limit repeated requests from one client with the sign-in
attempt limit and cool-down.

#### Scenario: Known account with email delivery

- **WHEN** a reset is requested for an existing account that has a
  configured address and the deployment has a mail transport configured
- **THEN** the generic success response is returned
- **AND** exactly one reset email is sent to that address

#### Scenario: Unknown account

- **WHEN** a reset is requested for a username with no account
- **THEN** the identical generic success response is returned
- **AND** nothing is sent anywhere

#### Scenario: Repeated requests are rate-limited

- **WHEN** one client exceeds the reset-request limit
- **THEN** further requests from that client receive the standard 429
  throttled envelope for the cool-down period

### Requirement: Reset tokens are single-use, short-lived, and stored as digests

A reset token SHALL carry at least 256 bits of randomness, SHALL be stored
only as a one-way digest, SHALL expire after a configurable lifetime
defaulting to 30 minutes, and SHALL be consumed by the first successful
confirmation; confirming with an invalid, expired, or consumed token SHALL
fail with one generic error and SHALL count against an attempt throttle.

#### Scenario: Expired token

- **WHEN** a token past its lifetime is presented for confirmation
- **THEN** the generic invalid-token error is returned
- **AND** no password changes

#### Scenario: Consumed token cannot be reused

- **WHEN** a token that already completed a reset is presented again
- **THEN** the generic invalid-token error is returned

#### Scenario: Storage holds only digests

- **WHEN** the reset-token store is examined
- **THEN** it contains only one-way digests of tokens, never raw tokens

#### Scenario: Repeated invalid confirmations are throttled

- **WHEN** a client exceeds the failed-confirmation limit
- **THEN** further confirmations receive the standard 429 throttled
  envelope regardless of the token presented

### Requirement: Completing a reset replaces the password and revokes sessions

A successful confirmation SHALL replace the account's password verifier —
the new password signs in from then on, the old one stops working — SHALL
revoke every existing session for that subject, and SHALL reject a new
password shorter than 12 characters; neither the password nor the token
SHALL appear in any response, log, or audit event.

#### Scenario: New password takes effect

- **WHEN** a valid token is confirmed with a new password
- **THEN** the new password authenticates
- **AND** the previous password is rejected

#### Scenario: Existing sessions are revoked

- **WHEN** a reset completes while sessions for that subject are live
- **THEN** each of those sessions is rejected as unauthenticated on its
  next request

#### Scenario: Short password rejected

- **WHEN** the confirmation supplies a password shorter than 12 characters
- **THEN** a validation error is returned
- **AND** no verifier changes

### Requirement: Admin-issued reset works without mail infrastructure

An admin SHALL be able to obtain a one-time reset link for any subject in
the response to an admin-gated request, with the same token properties, so
a reset completes where no mail transport or address mapping exists; the
action SHALL be recorded in the audit trail naming the acting admin and
the affected subject.

#### Scenario: Admin issues a link and the subject confirms it

- **WHEN** an admin requests a reset link for a subject and the subject
  confirms it
- **THEN** the subject's password is replaced under the reset requirements

#### Scenario: Developer is denied

- **WHEN** a `developer` subject requests a reset link for someone
- **THEN** the response is the standard 403 envelope

#### Scenario: No mail configured

- **WHEN** the deployment has no mail transport and no address mapping
- **THEN** an admin-issued link still completes a reset

### Requirement: The login screen offers recovery without enumeration

When a password method is configured the login screen SHALL offer a
password-recovery entry leading to the reset-request form; when the
deployment cannot deliver email the entry SHALL instead direct the user to
contact an administrator, and neither the screen, the login configuration
endpoint, nor the request response SHALL reveal whether an account exists.

#### Scenario: Email delivery available

- **WHEN** a password method is configured and the deployment can deliver
  reset email
- **THEN** the login screen offers the recovery entry and the form accepts
  a username submission

#### Scenario: Email delivery unavailable

- **WHEN** no mail transport or address mapping is configured
- **THEN** the recovery entry tells the user to contact an administrator
  instead of offering the request form

#### Scenario: Configuration endpoint stays presence-only

- **WHEN** the login configuration endpoint is queried
- **THEN** it reports only whether email delivery is configured
- **AND** no account names, addresses, or enrollment state appear

### Requirement: Enrolled password accounts require a second factor

When an account has TOTP enrolled, a correct password SHALL NOT establish
a session: sign-in SHALL return the standard 401 envelope with an
`mfa_required` code carrying a single-use challenge that expires within
minutes, and a session SHALL be established only by exchanging a valid
code or an unused recovery code through the verification route. A wrong
password SHALL keep today's generic 401 and throttle behavior unchanged.

#### Scenario: Password alone does not sign in

- **WHEN** the correct password is submitted for an enrolled account
  without a code
- **THEN** no session cookie is set
- **AND** the 401 `mfa_required` envelope carries a challenge

#### Scenario: Valid code establishes the session

- **WHEN** the challenge is exchanged with a current valid TOTP code
- **THEN** a session is established for that subject

#### Scenario: Wrong password stays generic

- **WHEN** a wrong password is submitted for an enrolled account
- **THEN** the generic authentication-failed 401 is returned exactly as
  for an unenrolled account
- **AND** no challenge or enrollment hint appears

#### Scenario: Expired or reused challenge

- **WHEN** a challenge that is expired or already exchanged is presented
- **THEN** the generic invalid-token error is returned
- **AND** no session exists

#### Scenario: OIDC sessions delegate the second factor to the provider

- **WHEN** a session is established through the OIDC sign-in flow
- **THEN** the control plane demands no local second factor on that
  session

### Requirement: TOTP codes verify with bounded skew and no replay

TOTP verification SHALL use HMAC-SHA1 with a 30-second period and 6-digit
codes (RFC 6238/4226) so standard authenticator apps interoperate, SHALL
accept only the current or adjacent period, SHALL reject any code whose
period is not later than the last accepted period for that subject, and
SHALL throttle failed verifications with the sign-in limit and cool-down.

#### Scenario: Current code accepted

- **WHEN** an enrolled user submits the code for the current period
- **THEN** verification succeeds

#### Scenario: Adjacent period accepted within skew

- **WHEN** a code for the previous or next period is submitted
- **THEN** verification succeeds

#### Scenario: Code outside the skew window rejected

- **WHEN** a code two or more periods away from the current one is
  submitted
- **THEN** a generic verification failure is returned

#### Scenario: Replayed code rejected

- **WHEN** a code whose period was already accepted is submitted again
- **THEN** it is rejected even though it would still verify by time alone

#### Scenario: Repeated failures are throttled

- **WHEN** one client exceeds the failed-verification limit
- **THEN** further verification attempts are rejected for the cool-down
  period regardless of the code submitted

### Requirement: Enrollment activates only after proof and issues recovery codes

Enrollment SHALL require an authenticated session plus the account
password, SHALL stay inactive — sign-in remains password-only — until one
valid TOTP code confirms the shared secret, and on activation SHALL issue
one-time recovery codes returned exactly once and stored only as digests;
the enrollment SHALL survive a control-plane restart.

#### Scenario: Pending enrollment is not enforced

- **WHEN** a password sign-in happens while an enrollment is unconfirmed
- **THEN** no second factor is demanded

#### Scenario: Activation issues recovery codes

- **WHEN** a valid code confirms the pending secret
- **THEN** TOTP is enforced at password sign-in
- **AND** one-time recovery codes are returned exactly once

#### Scenario: Recovery code signs in and is consumed

- **WHEN** an enrolled user exchanges the challenge with an unused
  recovery code
- **THEN** a session is established
- **AND** presenting that recovery code again is rejected

#### Scenario: Enrollment survives a restart

- **WHEN** the control plane restarts
- **THEN** previously enrolled accounts are still challenged at password
  sign-in

### Requirement: TOTP removal is credential-gated and admin-recoverable

A subject SHALL remove their own TOTP enrollment only with the account
password plus a valid code or unused recovery code; an admin SHALL remove
any subject's enrollment through an admin-gated route for authenticator
loss; every removal SHALL be recorded in the audit trail without secret
material.

#### Scenario: Removal without full credentials refused

- **WHEN** an enrolled subject asks to remove TOTP without supplying both
  the account password and a valid code or unused recovery code
- **THEN** the request is refused
- **AND** the enrollment stays active

#### Scenario: Admin recovers a locked-out subject

- **WHEN** an admin removes a subject's enrollment
- **THEN** password sign-in works for that subject without a second factor
- **AND** the action appears in the audit trail naming actor and subject
