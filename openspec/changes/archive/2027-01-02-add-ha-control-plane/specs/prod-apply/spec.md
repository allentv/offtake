# Spec Delta

## MODIFIED Requirements

### Requirement: Approval decisions are made through the API

The API SHALL expose `GET /api/apply-requests` (undecided requests by
default, filterable by status), and
`POST /api/apply-requests/{run_id}/approve` and
`POST /api/apply-requests/{run_id}/reject` to decide one, all on the
uniform error envelope: unknown run → 404 `not_found`; already decided →
409 `already_decided`; a run no longer awaiting approval (terminal) →
409 `run_not_awaiting`; wrong method → 405 `method_not_allowed`.

#### Scenario: Unknown request

- **WHEN** approve is posted for a run id with no approval request
- **THEN** the response is the 404 `not_found` envelope

#### Scenario: Double decision

- **WHEN** reject is posted for a request already approved
- **THEN** the response is the 409 `already_decided` envelope
- AND the recorded decision is unchanged

#### Scenario: Run died while pending

- **WHEN** approve is posted for a still-pending request whose run has
  already reached a terminal state
- **THEN** the response is the 409 `run_not_awaiting` envelope
- AND the record stays pending until rejected

#### Scenario: Concurrent decisions across control-plane processes

- **WHEN** two decision requests for the same pending approval are
  processed concurrently on different control-plane processes sharing the
  same store
- **THEN** exactly one succeeds and records its decision
- AND the other receives the 409 `already_decided` envelope
