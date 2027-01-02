# Spec Delta

## ADDED Requirements

### Requirement: Admins browse the audit trail in the control-plane UI

The Audit screen at `/audit` SHALL list `GET /api/audit` events newest-first
rendering timestamp, actor (identity and type), action, target, and outcome;
SHALL filter by `actor`, `action`, and `since` with the applied values
mirrored into the URL; SHALL continue older pages through the endpoint's
`cursor`/`next_cursor` keyset pagination; and SHALL render the admin-only
403 envelope and request failures as the shared error notice with retry and
an empty trail as the shared empty state.

#### Scenario: Filters narrow the trail and survive a refresh

- **WHEN** an admin applies actor and action filters and then reloads or
  shares the resulting URL
- **THEN** the same filters are active again and only events matching both
  are listed, each applied filter removable as a chip

#### Scenario: Older events continue without repeats or gaps

- **WHEN** more matching events exist than one page holds and the admin
  requests the next page
- **THEN** the returned events append after the last event already shown,
  no event from the previous page reappears, and the active filters stay
  applied

#### Scenario: A non-admin sees the refusal, not a blank screen

- **WHEN** a signed-in user without the admin role opens the Audit screen
- **THEN** the 403 envelope's message renders as the shared error notice
  with retry, never a blank screen or a swallowed failure

#### Scenario: An empty trail explains itself

- **WHEN** an admin opens the Audit screen on a deployment where no event
  has been recorded
- **THEN** the shared empty state explains that the trail has no events
  yet, rather than rendering an error
