# Tasks

## 1. Nav and docs

- [x] 1.1 Add the Settings area (last in the nav model in `web/src/app/`)
  with entries for Notification settings and Environment settings,
  including current-area highlight and the Settings → screen breadcrumb;
  extend `App.test.tsx` to assert both entries, their active states from a
  deep link, and the Settings highlight — the tripwire for future spec
  drift (design D3). Verify: `cd web && mise exec -- pnpm test`
- [x] 1.2 Update `docs/ui.md`: the nav description and screens table place
  both settings routes under the Settings area. Verify: documented nav
  matches the rendered nav.

## 2. Integration check

- [x] 2.1 Full gate green after the last change: `mise run check` plus the
  web gates (`cd web && mise exec -- pnpm install --frozen-lockfile &&
  mise exec -- pnpm test && mise exec -- pnpm build`), and the local dev
  server shows the Settings area navigating to both screens.

## Workflow follow-up

- Apply this change only after `add-notification-settings` and
  `add-environment-settings` are implemented (design D3); archive after
  review.
