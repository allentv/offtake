# Proposal

## Why

Alerting configuration lives in environment variables (`install.md`) and is
invisible until an incident — an operator discovers channels are unconfigured
from a log line *after* a failure went unnotified. dbt Cloud surfaces
notification channels as settings; Offtake operators need the same
"is my paging wired up?" answer, plus a way to prove it before it matters.

## What Changes

- **Notification settings screen** (`/settings/notifications`): per-channel
  status (Slack webhook / SMTP email — configured booleans only, secrets
  never leave the server), an explicit banner when no channel is configured,
  and a plain-language panel of what actually fires (final-attempt failures,
  freshness warn → warning, error → failure — the `run-alerting` contract).
- **Send test**: a "Send test notification" action backed by
  `POST /api/alerts/test`, delivering a test message through every
  configured channel with per-channel success/failure in the response.
- **New endpoint** `GET /api/alerts/channels` returning channel presence
  booleans, derived from the same environment variables `offtake.alerts`
  reads — one source of truth.

### Capabilities

#### New Capabilities

- none.

#### Modified Capabilities

- `run-alerting` — ADDED requirements: the notification configuration
  surface (status + banner) and the operator test-send. The delivery
  requirements themselves are unchanged.

### Impact

- Affected code: `src/offtake/webapi.py` (two endpoints),
  `src/offtake/alerts.py` (shared channel-detection helper), new
  `web/src/features/settings/notifications/`, `docs/ui.md`,
  tests (`tests/test_webapi_alerts.py`, web vitest).
- Contracts untouched: job spec `version: 1`, CLI exit codes, D7 layout.
- Sequencing: nav entry lands separately in `add-settings-nav` (this screen
  ships deep-linkable first).
