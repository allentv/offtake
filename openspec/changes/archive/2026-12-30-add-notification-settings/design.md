# Design

## Context

`src/offtake/alerts.py` decides channel availability from environment
variables at fire time (`OFFTAKE_SLACK_WEBHOOK_URL`;
`AIRFLOW__SMTP__SMTP_HOST` + `OFFTAKE_ALERT_EMAIL` recipient; both may be
set) and never raises on send failure. `webapi.py` is a stdlib threaded
`ApiHandler` with a uniform error envelope
(`{"error": {"code", "message"}}`). The SPA reads through `src/app/api.ts`;
screens follow the react-conventions skill.

## Goals / Non-Goals

**Goals:**

- One source of truth for "is channel X configured", shared by the firing
  path and the status endpoint.
- A test-send whose whole purpose is honest per-channel feedback.

**Non-Goals:**

- Editing channels from the UI — channels stay deploy-time env vars
  (`install.md`); no persistence layer, no config reload problem.
- Per-job channels, notification history, muting (future changes against
  this capability's spec).
- Auth on the endpoints — the stack is single-user everywhere today.

## Decisions

**D1 — Extract `alerts.configured_channels()` returning which channels are
configured.** Both `alerts.alert()` and the new `GET /api/alerts/channels`
call it. *Alternative:* the endpoint re-reads env vars itself — duplicated
detection logic that drifts the moment a channel is added.

**D2 — `POST /api/alerts/test` sends synchronously and reports per channel**
(`{"sent": {"slack": …, "email": …}, "failed": {…: reason}}`), reusing the
existing send helpers. No channels configured → standard error envelope
with a dedicated `unconfigured` code, nothing sent. *Alternative:* fire-and
forget with a status job — needs polling/storage for a one-shot manual
action; not worth it. The threaded server makes a blocking send acceptable
(SMTP timeouts are Airflow's SMTP config; Slack webhook is fast).

**D3 — Secrets never serialize.** The status endpoint returns booleans only
(`{"slack": true, "email": false}`) — no env values, no URLs, no addresses
beyond a masked recipient presence. The test response carries outcomes and
reasons, never credentials.

**D4 — Send failures are reported, not swallowed.** Run-path alert failures
stay log-and-continue (existing spec); the test endpoint instead returns
each channel's failure — that feedback is the feature.

**D5 — Frontend**: new feature module
`web/src/features/settings/notifications/` with the route registered in the
router (deep-linkable immediately); the nav entry belongs to
`add-settings-nav`. Reuses `ErrorNotice`/`EmptyState`; the send-test button
is disabled with the unconfigured banner explaining why.

## Risks / Trade-offs

- [Unauthenticated test endpoint triggers outbound sends] → accepted in the
  single-user MVP (same posture as `POST /api/jobs/{name}/run`); auth is a
  separate future capability.
- [Slow SMTP delays the response] → bounded one-shot manual action; a
  timeout surfaces as a failed channel in the response, not a hung screen.

## Migration Plan

Additive endpoints + new route; rollback = revert. No schema, env, or
contract changes.

## Open Questions

None.
