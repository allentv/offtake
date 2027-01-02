# Tasks

## 1. Shared primitive: optional FilterBar total

- [ ] 1.1 Make `total` optional in `web/src/app/FilterBar.tsx` (`total?: number`; when omitted render `{shown} {noun}` instead of `{shown} of {total} {noun}`) and add a case in `web/src/app/FilterBar.test.tsx` asserting the omitted-total format renders the count alone — verify: `cd web && mise exec -- pnpm exec vitest run src/app/FilterBar.test.tsx` passes with the existing `X of Y` cases unchanged.

## 2. Audit feature screen

- [ ] 2.1 Create `web/src/features/audit/routes.tsx` exporting `auditRoutes: RouteObject[]` with `path: "/audit"` and `handle: { crumb: "Audit" }` (the `develop/routes.tsx` pattern) — verify: `cd web && mise exec -- pnpm exec tsc --noEmit` stays clean.
- [ ] 2.2 Implement the Audit screen in `web/src/features/audit/AuditScreen.tsx`: first page via `useApi("/api/audit?…")`, `DataTable` columns timestamp / actor (identity + type) / action / target / outcome in newest-first order, `actor`/`action`/`since` inputs in the `FilterBar` children slot mirrored into the URL search params with applied values as removable chips (`onClear` resets all), a Load-more button appending `next_cursor` pages via `apiGet` (accumulator resets when the filter path changes), `EmptyState` for `"events": []`, `ErrorNotice` + Retry for every error including the admin-only 403, count rendered without `total` per design D4 — verify: typecheck clean and exercised by the group's tests in 2.3.
- [ ] 2.3 Add colocated `web/src/features/audit/AuditScreen.test.tsx` using `stubFetch` and `createMemoryRouter` deep links: rows render actor/action/target/timestamp newest-first; actor + action filters combine with AND and the applied URL restores them on reload; Load-more appends the next page with no duplicated rows and keeps the filters; a 403 envelope renders the error notice with retry (never blank); an empty trail renders the empty state; the count shows `N events` without a fabricated total — verify: `cd web && mise exec -- pnpm exec vitest run src/features/audit` passes.

## 3. Shell wiring (integration-owned files)

- [ ] 3.1 Spread `auditRoutes` into the app children in `web/src/app/router.tsx` beside `catalogRoutes` — verify: the deep-link test in 2.3 still passes and `src/app/App.test.tsx` runs green.
- [ ] 3.2 Add the `Audit` `NavLink` to both the desktop sidebar and the compact mobile bar in `web/src/app/App.tsx` (un-grouped block, between Catalog and the Settings group) and assert in `web/src/app/App.test.tsx` that the primary navigation exposes a link to `/audit` — verify: `cd web && mise exec -- pnpm exec vitest run src/app/App.test.tsx` passes.

## 4. Documentation

- [ ] 4.1 Add the `Audit` row to the Screens table in `docs/ui.md` (`/audit`, served from `GET /api/audit` with its filters and cursor continuation) and extend the nav summary sentence above the table with Audit; no endpoint row is added — `GET /api/audit` is already documented — verify: the row and sentence appear in `docs/ui.md` and match the shipped route and endpoint params.
- [ ] 4.2 Update the FilterBar line in `.agents/skills/react-conventions/SKILL.md` (`chips + shown of total count`) to reflect that the count omits `of total` when a screen passes no total — verify: the skill text matches `FilterBar.tsx`'s rendering after 1.1.

## 5. Integration checks

- [ ] 5.1 Run the CI-parity web gate: `cd web && mise exec -- pnpm install --frozen-lockfile && pnpm test && pnpm build` (`.woodpecker.yml` web job) — verify: all three commands exit 0.
- [ ] 5.2 Verify the repo's 500-line file budget over the new/edited files — verify: `uv run pytest tests/test_file_lengths.py` passes.

## Workflow follow-up

- Archive the change (`openspec archive add-audit-log-screen --yes`) and commit only after explicit user instruction; the pre-commit hook runs the full gate.
