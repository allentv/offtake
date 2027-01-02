# Proposal

## Why

The audit trail ships and is ratified — `GET /api/audit` (`src/offtake/webapi/admin_routes.py:72`, handler `src/offtake/webapi/admin.py:86`) already serves the filtered, keyset-paged, admin-only trail — but the control-plane UI has no surface for it: zero `audit` hits in `web/src/app/App.tsx` (nav) or `web/src/app/router.tsx` (routes). The gap is on record: `openspec/changes/archive/2026-12-31-add-audit-log/proposal.md:37` deferred "audit UI screen" as a follow-up. An operator or auditor today must curl the endpoint to answer "who did what, when."

## What Changes

- **New Audit screen** at `/audit` in the control-plane UI: a nav entry with an `Audit` breadcrumb, a dense newest-first table rendering each event's timestamp, actor (identity + type), action, target, and outcome, and the three filters the ratified endpoint actually supports — `actor`, `action`, `since` (AND-ed, RFC 3339) — mirrored into the URL so deep links and refresh restore them.
- **Keyset pagination** through the endpoint's opaque `cursor`/`next_cursor` and `limit` (1–500, default 50): older pages continue in place, never re-fetching or re-rendering the first page's events.
- **Failure semantics per the app-shell spec**: the admin-only `403` envelope and transport failures render the shared `ErrorNotice` with Retry, an empty trail renders the shared `EmptyState`, and a malformed filter value surfaces as the notice rather than a blank screen.
- **`docs/ui.md` conventions**: a Screens-table row for `/audit` (the `GET /api/audit` endpoint row already exists in the permission table, so no endpoint row is needed).
- **No server-side changes.** The write path (append-only, hash-chained, retention, JSON-schema validation) and the endpoint's contract are ratified by `add-audit-log` and stay untouched; the screen consumes `{"events", "next_cursor"}` as-is.

## Capabilities

### New Capabilities

- none — the screen is a view over an existing capability's ratified query contract.

### Modified Capabilities

- `audit`: one ADDED requirement — admins browse the trail in the control-plane UI (the capability already owns the admin query API and its filter/pagination semantics, so the viewer belongs beside it; reasoning in `design.md`).
- `app-shell`: `Persistent navigation exposes every area` gains the Audit nav entry (the shell requirement enumerates every top-level area; precedent: `add-prod-apply-approval` added Approvals the same way).

## Impact

- **New code**: `web/src/features/audit/` — `routes.tsx`, the screen, colocated `*.test.tsx` (follows `web/src/features/approvals/` and `web/src/features/catalog/`).
- **Touched (integration-owned)**: `web/src/app/router.tsx` spreads the feature's routes; `web/src/app/App.tsx` gains the `Audit` nav entry (desktop + compact bar).
- **Docs**: `docs/ui.md` Screens table row + the nav summary sentence.
- **Untouched**: all of `src/offtake/**` (audit store, emission, `audit.query`, `GET /api/audit` contract), the event schema, retention env var, `openspec/specs/audit` requirements about persistence/query/pagination.
- **Dependencies**: none on sibling changes — the endpoint shipped with `2026-12-31-add-audit-log` (archived).
