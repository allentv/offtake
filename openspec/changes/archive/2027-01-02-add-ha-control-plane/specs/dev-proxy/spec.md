# Spec Delta

## MODIFIED Requirements

### Requirement: Device login registers a revocable grant through the stack

The system SHALL provide `offtake dev login`, which generates a device
keypair, opens the stack's device-approval page for browser authentication
(seam: `add-login`), and — only after the authenticated identity approves —
registers a server-side device grant binding `device_id` and the public key
to that identity; a denied, abandoned, or unauthenticated approval SHALL
leave no grant.

#### Scenario: Successful registration

- **WHEN** a developer runs `offtake dev login`, authenticates in the
  browser, and approves the displayed device (label and key fingerprint)
- **THEN** the server stores a grant binding the device_id and public key
  to that identity
- AND the CLI exits 0 with the device recorded locally

#### Scenario: Approval page without a session

- **WHEN** the device-approval page is opened with no authenticated session
- **THEN** the developer is taken through the login flow first
- AND no grant exists until approval completes

#### Scenario: Approval denied or abandoned

- **WHEN** the authenticated identity denies the pending device, or the
  one-time registration expires before approval
- **THEN** no grant is created
- AND the CLI reports the denial or expiry and exits 2

#### Scenario: Approval served by another control-plane process

- **WHEN** the pending registration was created through one control-plane
  process and its poll and approval are served by another process sharing
  the same store
- **THEN** the approval registers the grant and the CLI completes within
  the registration's time-to-live
