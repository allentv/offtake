# Design

## Context

- The read side is ratified and shipped: `GET /api/audit` (`src/offtake/webapi/admin_routes.py:72-75`) calls `_audit_list(parse_qs(request.url.query))`; the handler (`src/offtake/webapi/admin.py:85-101`) documents filters `actor`/`action`/`since` AND-ed, `cursor`, `limit`, unknown params ignored, malformed values → `400 invalid_query`. `audit.query` (`src/offtake/audit.py:236-303`) validates `limit` (1–500, default 50), treats `cursor` as an opaque `seq` ceiling, applies `OFFTAKE_AUDIT_RETENTION_DAYS` before filters, and orders `seq DESC`. Events serialize via `_event_from_row` (`src/offtake/audit.py:217-234`): `{v, id, ts, actor{identity,type}, action, target, outcome, detail}`. Spec: `openspec/specs/audit/spec.md:222` (query API), `:265` (keyset pagination), `:12` (event contract).
- The UI has no audit surface: no `audit` hit anywhere in `web/src/app/` (nav `App.tsx`, routes `router.tsx`), and the deferred scope is on record at `openspec/changes/archive/2026-12-31-add-audit-log/proposal.md:37`.
- Screen conventions (`.agents/skills/react-conventions/SKILL.md`): features export `RouteObject[]` from `web/src/features/<area>/routes.tsx` (pattern: `web/src/features/approvals/routes.tsx`, `web/src/features/develop/routes.tsx:10-14`), which the router owner spreads into `web/src/app/router.tsx:47-73`; screens use `DataTable`/`FilterBar`/`EmptyState`/`ErrorNotice` and `useApi`/`apiGet` (`web/src/app/useApi.ts`, `web/src/app/api.ts:40`), with colocated `*.test.tsx` and `stubFetch` (`web/src/test/helpers.ts:4`). A list screen with a search input inside the FilterBar's `children` slot is the established shape (`web/src/features/catalog/CatalogScreen.tsx:104-119`).
- `app-shell` owns the nav enumeration: `openspec/specs/app-shell/spec.md:12` `Persistent navigation exposes every area`; nav additions have historically been folded in as MODIFIED deltas (`openspec/changes/archive/2026-12-29-add-catalog-support/specs/app-shell/spec.md`, `…/2026-12-31-add-prod-apply-approval/specs/app-shell/spec.md`).
- Docs convention (`docs/ui.md`): every screen gets a Screens-table row (`docs/ui.md:17`); `GET /api/audit` already has its endpoint row (`docs/ui.md:118`), so only the screen row (and the nav summary sentence at `docs/ui.md:12`) is pending.

## Goals / Non-Goals

**Goals:**
- A deep-linkable `/audit` screen that consumes the ratified endpoint exactly as specified — no server-side change anywhere in `src/offtake/**`.
- Filters and pagination that preserve the trail's semantics: AND-ed filters, newest-first order, keyset continuation with no repeats or gaps.
- Failure behavior per `app-shell`'s `No screen fails silently` (`openspec/specs/app-shell/spec.md:124`): 403 → error notice, empty trail → empty state.

**Non-Goals:**
- No change to the audit write path, event schema, retention, `audit.query`, or the `AuditPage` contract (ratified by `add-audit-log`).
- No `detail` column rendering (free-form JSON with no presentation contract — see Decisions D7), no client-side sorting (the contract pins newest-first order), no live polling (an append-only trail does not need a refresh cadence).
- No SIEM export, alerting on events, or forensic reporting (still deferred per `add-audit-log` proposal:37).

## Decisions

**D1 — Capability framing: ADDED requirement in `audit`, plus a MODIFIED nav requirement in `app-shell`.**
The screen is the viewer of a contract `audit` already owns (`Admins query the audit trail over the JSON API`, `openspec/specs/audit/spec.md:222`), and this repo puts each screen's behavior in its owning capability: the catalog screen in `data-catalog`, the Develop screen in `develop`, the login screen in `login`. Alternatives: (a) a new `audit-ui` capability — rejected: one requirement does not justify a new spec directory, and it would split the audit story across two capabilities; (b) app-shell only — rejected: app-shell owns shell-wide conventions (nav, chips, failure semantics), not what a screen renders. The nav enumeration itself *is* an app-shell requirement, so that part is a small MODIFIED delta following the catalog/approvals precedent — all six existing scenarios copied byte-identical, one scenario added.

**D2 — Route `/audit`, standalone nav entry, single `Audit` crumb.**
Nav placement: a `NavLink` in the un-grouped nav block between Catalog and the Settings group (`web/src/app/App.tsx:36` area), rendered in both the desktop sidebar and the compact mobile bar (two maps, `App.tsx:119`/`:180`). Breadcrumb via a route handle exactly like Develop (`web/src/features/develop/routes.tsx:10-14`): `handle: { crumb: "Audit" }`, spread into `router.tsx` children next to `catalogRoutes`. Alternatives: under Settings — rejected: Settings "describes the deployment, not data assets" (`App.tsx:34-35` comment; `docs/ui.md:12` frames it as exactly the two settings screens); under Orchestration — rejected: the trail is governance history, not run orchestration.

**D3 — Filters: three URL-synced inputs in the FilterBar's `children` slot, applied values as removable chips.**
`actor` (text), `action` (text), `since` (date) inputs; each non-empty value mirrors into `/audit?actor=…&action=…&since=…` (debounced like the catalog's `?q=`, so refresh/back/share restore the view — the router already refuses to revalidate on query-only navigation for exactly this pattern, `router.tsx:34-39`). Applied values are also projected into the FilterBar's `options`/`active` as chips (`actor: alice ×`), `onToggle` clears that filter, `onClear` clears all — one FilterBar, AND semantics, matching the convention that active values are opaque strings kind-split by the owning screen. Alternatives: (a) a hardcoded dropdown of catalog actions — rejected: no endpoint enumerates actions and the catalog lives in the spec, so a UI list would silently drift; (b) a native date picker for `since` — accepted in `type="date"` form, normalized to RFC 3339 before it hits the query string because the endpoint validates strictly (`audit.py:111` `_normalize_ts` → `400 invalid_query` at `admin.py:101-102`).

**D4 — The count under keyset pagination: make FilterBar's `total` optional rather than fabricate a number.**
`FilterBar` hardcodes `{shown} of {total} {noun}` (`web/src/app/FilterBar.tsx:115`) and is integration-owned, but the ratified response is `{events, next_cursor}` with no total by design (`openspec/specs/audit/spec.md:265` — count-free keyset), and adding a count endpoint would be a server-side contract change this change explicitly forbids. Decision: `total?: number` — omitted → render `{shown} {noun}` (`"50 events"`); every existing caller passes it and keeps `"X of Y"` byte-identical. The audit screen always omits it (a uniform honest count beats a format that flips when the trail exhausts). Alternatives: (a) `total = shown` while pages remain → renders a false "50 of 50"; (b) a `+1` lower bound → fake precision; (c) fetch every page up front → unbounded against `limit` 500 pages. The `visible result count` that `List screens are dense tables with filter chips` requires (`app-shell/spec.md:95`) is still shown.

**D5 — Pagination: append via "Load more", cursor held in screen state, filters reset the accumulator.**
First page: `useApi("/api/audit?" + filters)` (`useApi` keys on `path`, so a filter change refetches and the screen clears its accumulator). While `next_cursor != null`, a Load-more button fires `apiGet("/api/audit?" + filters + "&cursor=" + next_cursor)` and appends — the endpoint guarantees continuation never repeats or skips pre-existing events (`audit.py:248-250`, spec `:265`), so appending is sound even as new events arrive. Alternatives: (a) older/newer paging with a cursor stack — rejected: more state and a back-cursor is not in the contract (the trail is newest-first and append-only; readers walk older-ward); (b) offset math — impossible and by design (`cursor` is opaque).

**D6 — Failures: render the envelope; keep the nav entry unconditional.**
`useApi` already surfaces `error` + `errorStatus` (`useApi.ts:17-31`), so the screen maps any error to `ErrorNotice` + Retry (the 403 envelope message explains the admin-role requirement) and `events: []`/`next_cursor: null` to `EmptyState` — the same branching shape as `CatalogScreen.tsx:96-98`. The nav entry is not role-gated: nothing in the shell gates by role today, `Session` models only `{subject, method}` (`web/src/app/session.ts:6-9`), and the app-shell scenario requires Audit reachable from any screen. Alternative: gate on the session's `roles` (the API returns them, `docs/ui.md` permission table) — rejected: it adds role plumbing to the shell for a first occurrence, and the deep-link 403 path must render the notice anyway.

**D7 — Columns: timestamp, actor, action, target, outcome; `detail` deliberately omitted.**
The scope's four fields plus `outcome` (a pinned enum, `openspec/specs/audit/spec.md` `Event fields…`) render as plain cells; `actor.type` rides with the identity (e.g. `alice (human)`, `ci-runner (machine)`). `detail` is an arbitrary JSON object with no stable shape across actions, so a generic column would be noise; rendering it (row expansion) is a compatible follow-up that would add an `audit` scenario, not change one. Timestamps render through the screen-local formatter pattern (`web/src/features/runs/format.ts` analog) in the browser's local presentation of the RFC 3339 value — the value itself is never rewritten.

**D8 — Docs: one Screens row, one nav-sentence edit, no endpoint row.**
`docs/ui.md` Screens table gains `Audit | /audit | GET /api/audit — newest-first trail …` and the nav summary at `docs/ui.md:12` gains Audit; the endpoint row already exists (`docs/ui.md:118`).

## Risks / Trade-offs

- [Editing integration-owned `FilterBar`] → `total` is optional and backward-compatible; existing callers and their `filter-count` assertions are untouched; `tsc --noEmit` + the vitest suite cover the contract.
- [Non-admins see a nav entry that 403s] → the error notice carries the envelope's message (why it failed, retry affordance); accepted over first-in-the-shell role gating (D6).
- [Concurrent sibling changes] → six changes are landing in the same batch; this change touches only `web/src/features/audit/`, two `web/src/app/` files, and two `docs/ui.md` lines — keep those edits minimal to stay merge-clean with any sibling adding a Screens row or nav entry.
- [Exact-match-only `action`/`actor` filters] → partial matching would need server work; the chips + clear-all affordance keeps exact filters cheap to correct.
- [Omitting `detail`] → some context (e.g. the role name in `detail`) lives only there; mitigated by D7's compatible follow-up path.

## Migration Plan

None — purely additive: a new route, nav entry, feature directory, and docs rows; no data, API, or config migration.

## Open Questions

None — every choice above is resolved with a stated trade-off.
