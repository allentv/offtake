# Tasks

## 1. Durable state: routing, mutes, and history records

- [ ] 1.1 Add the routing document helper (`control-plane/alert-routing.json`, per-job channel-set map) over `artifacts.write_event`/`read_event`, with unit tests covering save/load on both filesystem and `s3://` backends and absent-key = empty map
- [ ] 1.2 Add the mute document helper (`control-plane/alert-mutes.json`) with create enforcing a required `expires_at` and the `OFFTAKE_MUTE_MAX_DAYS` cap (default 7), list, and delete; verify rejection cases (missing expiry, over-cap) and expiry evaluation (`now < expires_at`) in unit tests
- [ ] 1.3 Add the history record writer/querier (`control-plane/notifications/<day>/<id>.json`, one record per attempt per channel: timestamp, level, job, run id or test origin, channel, outcome sent/failed/suppressed/unconfigured, reason, no secrets) with tests for write, filtered newest-first query with bounded pages, and the age-based retention sweep honoring `OFFTAKE_ALERT_HISTORY_RETENTION_DAYS` (default 30); document both env vars in `docs/alerting.md`

## 2. Send-path integration (alerts.py)

- [ ] 2.1 Implement channel resolution in `_notify` — job override ∩ configured, else all configured — and verify by unit test: default routing, override subset, override-to-unconfigured collapsing to the existing unconfigured warning path
- [ ] 2.2 Add the mute gate before transmission: active global/job mute → skip transmit, record a `suppressed` history record, leave the run untouched; expired or absent mute → normal delivery; verify all cases (including test sends bypassing mutes) in unit tests
- [ ] 2.3 Record history for every attempt (sent, per-channel failure reason, unconfigured, suppressed, test origin) and enforce fail-open: history write failure or routing/mute read failure logs a warning and never blocks or alters delivery; verify with fault-injection unit tests (store raising on read and on write)

## 3. API endpoints

- [ ] 3.1 Add `GET /api/alerts/history` with job/run/channel/level/outcome filters plus limit/cursor, same guard posture and error envelope as the existing alert routes; verify filter, ordering, and pagination behavior with route tests
- [ ] 3.2 Add mute CRUD (`GET /api/alerts/mutes`, `POST /api/alerts/mutes`, `DELETE /api/alerts/mutes/{id}`) and routing CRUD (`GET/PUT /api/alerts/routing`); verify the standard envelope rejection of a mute without expiry or beyond the cap, and that responses never serialize secrets (routing stores channel names only) with route tests

## 4. Notification settings screen

- [ ] 4.1 Add the per-job routing section (jobs from `GET /api/jobs`, default/specific-channel selector per row, save via the routing API) and verify with component tests: default state, override saved and reflected, API error surfaced through `ErrorNotice`
- [ ] 4.2 Add the mute controls (scope global/job, duration presets + custom, active mutes with remaining time, end-early delete) and verify with component tests: active mute listed with countdown, expiry rejection surfaced, empty state
- [ ] 4.3 Add the recent-history section (filters for job/channel/outcome, newest first, reuse `DataTable`/`EmptyState`) and verify with component tests: filtered rows render, empty state (not an error) when no records exist

## 5. Documentation and integration

- [ ] 5.1 Update `docs/alerting.md` — routing resolution, muting with the expiry cap, history query/retention, and the fail-open guarantees — and verify each documented env var and endpoint matches the implementation
- [ ] 5.2 Run the full verification gate (`pytest`, `cd web && pnpm test && pnpm build`, `pyrefly`, ruff via the pre-commit hook) and verify it passes with no regressions to the existing `run-alerting` tests (failed-run send, unconfigured warning, freshness levels, test-send outcomes)

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied (`openspec archive add-notification-history-muting --yes`), then `openspec validate --specs`.
