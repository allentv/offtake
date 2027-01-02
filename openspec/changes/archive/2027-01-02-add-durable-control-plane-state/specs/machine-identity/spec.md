# Spec Delta

## MODIFIED Requirements

### Requirement: Credentials are admin-issued and revealed exactly once

Issuing a machine credential SHALL require the admin role (resolved per
the RBAC contract), SHALL return the opaque token exactly once in the
issuance response (API) or on stdout (CLI), and SHALL persist only a
one-way hash — no listing, logging, or later read SHALL reveal the token.

#### Scenario: Issuance returns the token once

- **WHEN** an admin issues a credential with name `ci` and scope `ci:run`
- **THEN** the response contains the credential id and the full token
- AND a subsequent list of credentials contains no token value

#### Scenario: Non-admin issuance is denied

- **WHEN** an authenticated identity without the admin role requests
  issuance through the API
- **THEN** the request is rejected with a 403 error envelope
- AND no credential is created

#### Scenario: Storage holds no usable secret

- **WHEN** the credential store is examined at rest, whichever backend the
  configured store root selects
- **THEN** it contains only one-way hashes and metadata (id, name,
  scopes, timestamps)
- AND no value that can be presented as a token

#### Scenario: The stored credential survives a control-plane restart

- **WHEN** the control-plane process restarts while the store retains its
  data
- **THEN** the previously issued credential still authenticates
- AND it still carries the same id, name, and scopes
