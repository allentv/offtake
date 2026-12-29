# Tasks

## 1. API surface

- [ ] 1.1 Extract `alerts.configured_channels()` as the single source of
  channel detection and add `GET /api/alerts/channels` returning presence
  booleans only (no secrets in any payload), with tests in
  `tests/test_webapi_alerts.py` covering configured, partially configured,
  and unconfigured payloads and asserting no env value ever appears.
  Verify: `uv run pytest tests/test_webapi_alerts.py -q`
- [ ] 1.2 Add `POST /api/alerts/test` — synchronous send through every
  configured channel with per-channel outcomes; unconfigured → standard
  error envelope with `unconfigured` code and nothing sent; a rejecting
  channel is reported while the others still send. Tests mock the send
  helpers and cover all three spec scenarios. Verify:
  `uv run pytest tests/test_webapi_alerts.py -q`

## 2. Screen and docs

- [ ] 2.1 Build `web/src/features/settings/notifications/` and register its
  route: channel status, unconfigured banner, what-fires panel, send-test
  action (disabled while unconfigured), following
  `.agents/skills/react-conventions`; vitest component tests per spec
  scenarios (statuses render, banner appears, test success/failure states).
  Verify: `cd web && mise exec -- pnpm test`
- [ ] 2.2 Document the screen and both endpoints in `docs/ui.md` (screens
  table + endpoint table). Verify: the documented routes and payload match
  `uv run python -m offtake.webapi` responses.

## 3. Integration check

- [ ] 3.1 Full gate green after the last change: `mise run check` plus the
  web gates (`cd web && mise exec -- pnpm install --frozen-lockfile &&
  mise exec -- pnpm test && mise exec -- pnpm build`).

## Workflow follow-up

- `add-settings-nav` adds the nav entry; archive this change after review.
