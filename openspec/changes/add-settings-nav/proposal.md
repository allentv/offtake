# Proposal

## Why

The two settings screens (`add-notification-settings`,
`add-environment-settings`) ship deep-linkable but unreachable from the left
nav, and the `app-shell` spec enumerates nav areas verbatim — new areas must
be added to that requirement deliberately, not by silent edit.

## What Changes

- Add a **Settings** area to the persistent left nav with two entries —
  Notification settings (`/settings/notifications`) and Environment
  settings (`/settings/environments`) — highlighted and breadcrumbed like
  every other area (area → list → detail convention: Settings → screen).
- Update the `app-shell` navigation requirement's area enumeration and add
  a scenario covering reaching Settings from any screen.

### Capabilities

#### New Capabilities

- none.

#### Modified Capabilities

- `app-shell` — MODIFIED requirement: "Persistent navigation exposes every
  area" gains the Settings area and its scenario.

### Impact

- Affected code: `web/src/app/` (nav model + `App.test.tsx` assertions),
  `docs/ui.md` (screens + nav tables).
- **Depends on** `add-notification-settings` and `add-environment-settings`
  being implemented first — its scenarios reference both screens; this
  change is the last of the three to apply.
- Contracts untouched.
