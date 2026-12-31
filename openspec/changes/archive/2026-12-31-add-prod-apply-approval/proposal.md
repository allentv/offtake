# Proposal

## Why

Prod applies are the single serialized write path into the production
warehouse, but today any principal who can reach the control plane can
trigger one and ship to prod unilaterally. Enterprise governance (the
MVP's stated next direction) requires a human sign-off step — separation
of duties between requester and approver — before the apply pool ever
starts a prod write, without weakening the queue guarantees that make
applies safe.

## What Changes

- **Approval gate on every apply run**: an apply run (API/UI-triggered,
  rerun, or scheduler-created) enters `pending-approval` at creation and
  holds there — off the `offtake_prod_apply` pool — until an approval
  releases it into the existing queue (`approved → queued → running →
  outcome`). The pool mechanics, FIFO serialization among released
  applies, last-writer-wins state comparison, and success-only manifest
  publish are unchanged.
- **Approval API**: `GET /api/apply-requests` plus
  `POST /api/apply-requests/{run_id}/approve` and `.../reject`, all on
  the uniform error envelope. The approver must hold the `admin` role
  (roles and fresh per-request resolution come from the in-flight
  `add-rbac` change — consumed, not redefined here), and when requester
  and approver are both known identities they must differ (separation of
  duties).
- **Decisions are audited**: every approve/reject emits an audit event
  through the platform audit hook; persistence is owned by the in-flight
  `add-audit-log` change.
- **Job-spec field `approval_exempt`** (optional bool, default false,
  apply jobs only): scheduled applies are gated by default; a spec opts a
  job out explicitly. Added to `version: 1` as a backward-compatible
  optional key — existing specs validate unchanged, and the repo's
  unknown-keys-rejected strictness means an old Offtake build rejects the
  key loudly instead of silently running ungated applies.
- **No auto-expiry in v1**: pending requests never time out; rejected and
  abandoned request behavior is specified (rejection terminates the run
  without executing the chain; abandonment means the run waits until an
  admin decides).
- **Control-plane Approvals screen** (`/approvals`, Orchestration →
  Approvals): pending-request list with approve/reject actions — described
  at screen level only; the API is the contract, detailed UI is a
  follow-up.

### Capabilities

#### New Capabilities

- none.

#### Modified Capabilities

- `prod-apply`: approval-gate lifecycle on apply runs (pending-approval
  before queue entry), the approval decision API with error envelopes,
  separation of duties, admin requirement, no-expiry/rejection semantics,
  audit hook on decisions, the `approval_exempt` spec field, and the
  screen-level Approvals surface; the existing observability and FIFO
  requirements are updated to place queue entry after approval.
- `app-shell`: status vocabulary gains a "Pending approval" chip (and
  rejected applies map to Cancelled), and the left nav gains the
  Approvals entry under Orchestration.

### Impact

- Affected code: `src/offtake/orchestrators/airflow.py` (gate task ahead
  of the apply chain, off the pool), `src/offtake/webapi.py` (approval
  routes, approval record on trigger, history chip overlay),
  `src/offtake/jobspec.py` (`approval_exempt` validation),
  `web/src/` (Approvals screen, status chip), `docs/job-spec.md`,
  `docs/ui.md`, tests.
- Dependencies on in-flight changes (named hand-offs, not redefined):
  `add-rbac` (admin role, identity→roles resolved fresh per request),
  `add-login` (session identity as requester/approver principal),
  `add-audit-log` (persistence of decision audit events).
- Integration point only: `add-notification-settings` — a pending
  approval could later fan out to alert channels; no notification
  behavior in this change.
- Unchanged contracts: job spec `version: 1` (new optional key only),
  CLI exit codes, D7 artifact layout, single-slot pool mechanics,
  last-writer-wins, success-only manifest refresh, CI-side behavior (no
  CI gates here).
- Out of scope: RBAC internals, notification channels, detailed
  approval UI, auto-expiry/sweeper policies.
- Sync ordering: this change's `app-shell` nav delta is written as a
  superset of the in-flight `add-settings-nav` nav delta (it includes
  the Settings entries); archive `add-settings-nav` before this change
  so the superseding requirement text applies last.
