---
name: react-conventions
description: Frontend conventions for the Offtake control-plane UI (web/) — stack and toolchain, layout, shared primitives, API client, testing patterns, and code style. Use when writing or reviewing React/TypeScript code under web/.
---

# React conventions — control-plane UI

## Stack and toolchain

- Vite + React 19 + TypeScript, Tailwind v4, react-router-dom v7 (data
  routers), vitest + @testing-library/react (jsdom).
- node/pnpm are pinned in `mise.toml`; bare `node`/`pnpm` resolve to the
  wrong versions. ALWAYS prefix:
  - `cd web && mise exec -- pnpm exec vitest run <paths>` — scoped tests
  - `cd web && mise exec -- pnpm exec tsc --noEmit` — typecheck
  - `cd web && mise exec -- pnpm build` — typecheck + bundle to `web/dist`
- The lockfile is committed; CI's `web` job (`.woodpecker.yml`) runs
  `pnpm install --frozen-lockfile && pnpm test && pnpm build`. New
  dependencies are a design decision — discuss before `pnpm add`.

## Layout (design D6)

- `web/src/app/` — shell and shared primitives (integration-owned; feature
  code never edits these):
  - `App.tsx` shell: left nav, breadcrumb (`Crumb` type — static string or
    `({ params }) => string` for detail screens), `<Outlet/>`.
  - `router.tsx` route table; features export `RouteObject[]` from their own
    `routes.tsx`, the router owner spreads them in.
  - `api.ts` (`apiGet`/`apiPost`, `ApiError` from the JSON envelope),
    `useApi.ts` → `{ data, error, loading, reload }`.
  - `StatusChip.tsx` — dbt Cloud run-status vocabulary (Queued, Starting,
    Running, Success, Error, Cancelled); `statusForState` maps orchestrator
    states (queued→Queued, running→Running, success→Success, failed→Error;
    unknown→Error). The optional `status` prop renders a pre-mapped label
    (used for DAG-step statuses from the API).
  - `DataTable` (dense tables), `FilterBar` (chips + `shown of total` count),
    `EmptyState` (title/hint), `ErrorNotice` (message + Retry).
- `web/src/features/<area>/` — one directory per area (`jobs`, `runs`,
  `freshness`): screens, feature-local helpers/types, colocated
  `*.test.tsx`, `routes.tsx`.

## API expectations

- Everything is JSON; failures are `{error: {code, message}}`. Go through
  `useApi`/`apiGet`/`apiPost` so errors render as `ErrorNotice` + Retry —
  never a blank screen or a swallowed failure.
- `results: null` / `logs: null` mean the run snapshot is absent → render an
  `EmptyState` explanation, NOT an error. Endpoint shapes: `docs/ui.md`.
- Never derive state the backend already provides (e.g. map chips from the
  API's `status`, or run states via `statusForState` — one mapping place per
  design D5).

## Testing

- Colocated `<Screen>.test.tsx`; vitest + RTL; stub HTTP with
  `stubFetch(responses)` from `src/test/helpers.ts` (RTL cleanup is
  registered in `src/test/setup.ts` — do not re-register).
- Render routed screens with
  `createMemoryRouter([{ path: "/", element: <App/>, children: [...] }], { initialEntries: ["/deep/link"] })`
  to cover deep-link/refresh behavior.
- Assert user-visible behavior (rows, chips, counts, notices, hrefs) —
  never source text or incidental markup.

## Code style

- Every file stays under the repo's 500-line budget (enforced by
  `tests/test_file_lengths.py` across `tests/`, `src/`, `dags/`, and
  `web/src`): split screens into subcomponents and tests into
  behavior-focused modules before crossing it — the budget never moves.
- Static imports only — `await import()` is forbidden for known modules.
- No single-expression helper functions unless exported contract, ≥3
  call sites, or callback identity.
- Filtering: one `FilterBar` per screen; active values are opaque strings —
  kind-split by membership in your own value sets with AND semantics.
- Tailwind theme tokens live in `src/index.css` (`--color-fg/muted/border/
  surface/surface-alt/accent`); status-chip colors are the stock palette
  classes in `StatusChip`.
- For visual-design judgment beyond these conventions (hierarchy, spacing,
  color choices, empty-state copy, motion), load the `impeccable` skill.
