# Spec Delta

## ADDED Requirements

### Requirement: Password-reset and MFA lifecycle changes are recorded

The system SHALL persist one audit event per lifecycle step:
`auth.password-reset.request` (self-service request), `auth.password-reset.issue`
(admin link), `auth.password-reset.complete` (successful confirmation),
`auth.mfa.enroll` (activation), `auth.mfa.unenroll` (removal); actor is the
acting principal — the affected subject for self-service steps, the acting
admin for admin steps — and `detail` SHALL never carry a password, token,
shared secret, or recovery code.

#### Scenario: A self-service reset runs its course

- **WHEN** a reset is requested and later confirmed for a subject
- **THEN** one `auth.password-reset.request` and one
  `auth.password-reset.complete` event persist naming that subject
- **AND** no password or token appears in either event

#### Scenario: An admin issues a reset link

- **WHEN** an admin obtains a reset link for a subject
- **THEN** one `auth.password-reset.issue` event persists naming the
  admin as actor and the subject as target

#### Scenario: MFA enrollment changes

- **WHEN** a subject activates TOTP, or a subject or admin removes it
- **THEN** one `auth.mfa.enroll` or `auth.mfa.unenroll` event persists
  naming the acting principal
- **AND** no shared secret or recovery code appears in the event

#### Scenario: New actions validate against the schema

- **WHEN** any of these events is emitted
- **THEN** it validates against the committed audit-event schema, whose
  action catalog includes them as an additive, change-pinned edit
