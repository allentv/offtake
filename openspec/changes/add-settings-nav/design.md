# Design

## Context

The nav model and its tests live in `web/src/app/` (`App.tsx`,
`App.test.tsx`); every area currently enumerates as Orchestration (Jobs,
Runs) and Data sources (Freshness, Lineage, Catalog). The `app-shell`
spec's navigation requirement names those areas verbatim, and the two
settings screens (`add-notification-settings`,
`add-environment-settings`) ship deep-linkable but absent from the nav.

## Goals / Non-Goals

**Goals:**

- Settings as a third top-level nav area with both entries, highlighted and
  breadcrumb-tracked like every other area; spec and tests updated to match.

**Non-Goals:**

- Any new screen or endpoint (owned by the other two changes).
- Sub-pages under Settings beyond the two entries (future areas extend the
  same pattern).

## Decisions

**D1 — Settings is its own top-level area, placed last in the nav** — not
under Data sources: it describes the deployment (alerting, environments),
not data assets; dbt Cloud likewise keeps Settings separate from
Explorer. *Alternative:* fold into Data sources — wrong cohesion, and it
would force another `app-shell` enumeration change later.

**D2 — Breadcrumb treats Settings as area → screen** ("Settings /
Notification settings"): the two entries are siblings with no list layer,
matching the existing area → list → detail convention where detail screens
breadcrumb directly.

**D3 — Apply this change last.** Its scenarios reference both screens;
implementing before them would put dead links in the nav. The dependency is
recorded in the proposal and tasks; nothing in the code enforces order
beyond review.

## Risks / Trade-offs

- [Nav enumeration drifts from the spec again] → the `App.test.tsx`
  nav assertions added here are the tripwire: adding a nav area without a
  spec edit fails the suite.

## Migration Plan

Frontend-only (nav model + tests + `docs/ui.md` tables). Rollback = revert.

## Open Questions

None.
