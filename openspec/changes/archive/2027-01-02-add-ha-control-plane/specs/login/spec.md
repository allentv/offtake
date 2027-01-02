# Spec Delta

## MODIFIED Requirements

### Requirement: Password sign-in is validated and throttled

The system SHALL establish an authenticated session when the submitted
credentials match a configured account, SHALL reject failures with a
generic error that does not reveal whether the account exists, and SHALL
temporarily block further attempts after repeated failures.

#### Scenario: Correct credentials

- **WHEN** valid credentials are submitted
- **THEN** a session is established
- AND the user lands authenticated in the application

#### Scenario: Wrong password

- **WHEN** an invalid password is submitted
- **THEN** a generic authentication-failed error is shown
- AND the response does not distinguish unknown account from wrong password

#### Scenario: Repeated failures are blocked

- **WHEN** a client exceeds the failed-attempt limit
- **THEN** further attempts are rejected for a cool-down period
  regardless of credentials

#### Scenario: Attempt limit counts across control-plane processes

- **WHEN** a client reaches the failed-attempt limit through requests
  spread across two or more control-plane processes sharing the same
  store
- **THEN** further attempts are rejected for the cool-down period,
  whichever process serves them

### Requirement: OIDC sign-in establishes a session through the provider

The system SHALL support OIDC authorization-code sign-in with PKCE against
a discovery-configured provider: a successful callback SHALL establish an
authenticated session, and a failed, rejected, or cancelled callback SHALL
return to the login screen with an error and no session.

#### Scenario: Successful round trip

- **WHEN** the provider callback delivers a valid authorization code result
- **THEN** a session is established for the provider-asserted identity

#### Scenario: Failed callback

- **WHEN** the callback arrives with an error or a failed validation
- **THEN** the user returns to the login screen with an error message
- AND no session exists

#### Scenario: Callback served by another control-plane process

- **WHEN** the sign-in is initiated through one control-plane process and
  the provider callback arrives at another process sharing the same store
- **THEN** a session is established for the provider-asserted identity

### Requirement: Sessions are revocable and expire

The system SHALL authenticate subsequent requests with an HttpOnly session
cookie, SHALL invalidate the session on logout, and SHALL reject expired
or absent sessions as unauthenticated.

#### Scenario: Logout ends access

- **WHEN** an authenticated user logs out
- **THEN** the session is invalidated
- AND the next request is unauthenticated

#### Scenario: Expired session

- **WHEN** a session past its expiry is used
- **THEN** the request is treated as unauthenticated

#### Scenario: Session honored by any control-plane process

- **WHEN** a session established through one control-plane process is used
  in a request handled by another process sharing the same store
- **THEN** the request is authenticated until the session expires

#### Scenario: Logout applies to every control-plane process

- **WHEN** a session is ended through one control-plane process and a later
  request carrying that session is handled by another process
- **THEN** the request is unauthenticated
