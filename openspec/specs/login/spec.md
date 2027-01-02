# login Specification

## Purpose

Keep the control plane behind an explicit login: operators authenticate
with a local password or through an OIDC provider, hold a revocable
session, and find the UI and API uniformly protected — no unauthenticated
path to read data or trigger runs.

## Requirements

### Requirement: The login screen offers each configured method

The UI SHALL provide a login screen at `/login` presenting a password form
when a password method is configured and an OIDC sign-in action when an
OIDC provider is configured, and SHALL present an explicit setup-guidance
state — naming what to configure — when neither method is configured.

#### Scenario: Both methods configured

- **WHEN** the login screen is opened with password and OIDC configured
- **THEN** both the password form and the OIDC sign-in action are shown

#### Scenario: OIDC only

- **WHEN** only an OIDC provider is configured
- **THEN** the screen offers OIDC sign-in only
- AND no password form is rendered

#### Scenario: Nothing configured

- **WHEN** no authentication method is configured
- **THEN** the screen shows setup guidance instead of a login form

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

### Requirement: Accounts store only password verifiers

Local password configuration SHALL contain only one-way password verifiers,
never plaintext passwords, and neither the API nor any log SHALL expose a
verifier or a submitted password.

#### Scenario: Configuration inspected

- **WHEN** the local password configuration is examined
- **THEN** it contains only verifier values
- AND no plaintext password material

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

### Requirement: The UI and API are uniformly protected

Every API route other than health, the version pin (`GET /api/version`),
and the authentication routes SHALL return the standard 401 error
envelope without a valid session or machine credential, and the SPA
SHALL send unauthenticated deep links to the login screen rather than
rendering protected content.

#### Scenario: API without a session

- **WHEN** a protected API route is requested with no session cookie and
  no `Authorization` header
- **THEN** the standard error envelope with a 401 status is returned

#### Scenario: Deep link while signed out

- **WHEN** a browser URL for a protected screen is opened without a session
- **THEN** the login screen is shown instead of the screen's data

#### Scenario: Version pin reachable without a session

- **WHEN** `GET /api/version` is requested without a session
- **THEN** it returns 200 with the stack's version pin, so a pre-grant
  `offtake doctor` can compare local dbt against the stack

### Requirement: The authenticated identity is exposed

The system SHALL expose the current session's subject and authentication
method through an authenticated endpoint so screens can display who is
signed in.

#### Scenario: Session introspection

- **WHEN** an authenticated request asks for the current session
- **THEN** the response names the subject and whether password or OIDC
  established it
