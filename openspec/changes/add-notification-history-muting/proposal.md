# Proposal

## Why

The Notification settings screen ships channel status and test sends, but operators still cannot answer the three questions that matter once alerting is in production: *does this noisy job page the same channel as everything else?*, *was anything actually sent last night, and did it arrive?*, and *can I silence this during maintenance without editing env vars?* These three gaps were explicitly recorded as future work against the `run-alerting` capability when notification settings landed (`openspec/changes/archive/2026-12-30-add-notification-settings/design.md:25`).

## What Changes

- **Per-job channel routing** — a per-job override that routes a job's alerts to a chosen subset of the configured channels instead of the global default (every configured channel); resolution is override → default, intersected with what is configured; configured from the existing Notification settings screen and persisted durably.
- **Notification history** — a durable, queryable record of every notification attempt: when, at what level, for which job/run (or test), to which channel, and the delivery outcome (sent / failed / suppressed / unconfigured) with failure reasons but never secrets; exposed through a query API and shown on the Notification settings screen; bounded by retention.
- **Muting** — suppress transmission of run-triggered notifications globally or per job for a declared window, without stopping or altering the underlying runs; every mute carries a mandatory expiry (and a maximum window) so a mute can never silently become permanent; active mutes are visible with their remaining time.
- Recording history never depends on delivery: muting, send failures, or an unreachable history store change what is transmitted or stored, never whether the run's notification is attempted and recorded — the ratified `run-alerting` "failed runs send notifications" guarantee stays byte-identical (this change only adds requirements).

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `run-alerting` — adds three requirements (per-job routing, muting with mandatory expiry, durable history) plus a UI-operations requirement; all ADDED, no existing requirement or scenario changes.

## Impact

- **Alert send path**: `src/offtake/alerts.py` (`configured_channels`, `notify_failure`/`notify_warning`, `_notify`, `failure_callback` — the single fire point) and the freshness warning call site `src/offtake/orchestrators/airflow_tasks.py:58`; sends run in both the Airflow worker and the `ui-api` service (test sends, `src/offtake/webapi/admin_routes.py:102-119`).
- **Store**: new record/config keys under `$OFFTAKE_ARTIFACTS_ROOT` (the project's durable-state root, `src/offtake/artifacts.py:10,26`), reusing `write_event`/`list_objects` (`src/offtake/artifacts.py:305,218`); follows the `control-plane/` key convention of sibling change `add-durable-control-plane-state`.
- **API**: new `GET /api/alerts/history`, mute CRUD, and routing read/write alongside the existing `GET /api/alerts/channels` / `POST /api/alerts/test` (`src/offtake/webapi/admin_routes.py:102,109`); same guard posture (undeclared routes default to admin) and error envelope.
- **UI**: `web/src/features/settings/notifications/` grows routing, mute, and history sections; no router change (route already registered at `web/src/app/router.tsx:14,71`).
- **Docs**: `docs/alerting.md` gains routing/mute/history sections.
- **Sibling boundary**: `add-control-plane-alert-delivery` (same batch) covers *control-plane* signals (audit/HA/backup events); this change covers only run-originated notifications (failures, freshness, tests) and does not touch control-plane alerting.
