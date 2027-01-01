# Tasks

## 1. Screen scaffold and navigation

- [x] 1.1 Create `web/src/features/develop/` (`routes.tsx`, `DevelopScreen.tsx`) with the `/develop` route registered in `web/src/app/router.tsx` as a static sibling of `/data-sources` carrying `handle: { crumb: "Develop" }`, and verify a deep link to `/develop` renders the screen with breadcrumb "Develop" (route test).
- [x] 1.2 Add the Develop nav entry to both the desktop sidebar and the compact top-bar in `web/src/app/App.tsx`, and verify `App.test.tsx`-style assertions see the link in both bars.
- [x] 1.3 Implement the exact-node-name text input with `?node=` prefill, and verify a test that loading `/develop?node=my_model` fills the input while a bare `/develop` loads empty.
- [x] 1.4 Add the `/develop` screen row (route, breadcrumb, data source) to `docs/ui.md`'s Screens table and verify `mise run docs-build` passes.

## 2. Actions and results

- [x] 2.1 Implement the three explicit actions (Compile, Preview with limit input bounded 1–1000 default 100, Freshness with optional source name) calling `POST /api/develop/{compile,preview,freshness}` via `apiPost`, each with its own pending state; verify a test per action asserts the request body (`select`, `limit` only where set, `{"select": …}` or `{}` for freshness) and the pending state.
- [x] 2.2 Render compile success: compiled SQL block with a copy affordance, environment, and duration; verify with a stubbed 200 `ok: true` response.
- [x] 2.3 Render preview success with `DataTable` over the union of row keys, `row_count`, duration, and a visible truncation marker when `truncated: true`; include the empty-row case; verify with stubbed responses for truncated, untruncated, and zero-row payloads.
- [x] 2.4 Render freshness results as one row per source with a pass/warn/error `StatusChip` plus duration; verify with a stubbed multi-result payload.
- [x] 2.5 Render `ok: false` structured errors (node + message list) as the action's inline result for all three actions, without navigation; verify the URL is unchanged and the list renders from stubbed 200 `ok: false` payloads.

## 3. Bounds, errors, and supersede

- [x] 3.1 Implement latest-wins supersede: starting an action aborts the previous in-flight request of the same action and only the latest response writes state; verify a test where a slow first preview resolves after a fast second one and the second's result is displayed.
- [x] 3.2 Verify editing the node-name input or limit alone sends no request (call-count assertion over a debounce window).
- [x] 3.3 Render error envelopes through `ErrorNotice` with Retry for 400/403/404/413 and the `execution_timeout` 504 message; verify per-status tests from stubbed `ApiError` responses, including a retry that re-issues exactly one request.
- [x] 3.4 Verify a viewer-role 403 shows the retryable notice and no result, with no client-side role logic in the screen (no `roles` field consumed).

## 4. Integration checks

- [x] 4.1 Run `cd web && pnpm test && pnpm build` and verify green (tsc + vite).
- [x] 4.2 Verify no changes under `src/offtake/` (`git diff --stat src/` empty) — the change is UI-only.
- [x] 4.3 Run `mise run docs-build` and `openspec validate add-develop-screen`, and verify both pass.

## Workflow follow-up

- On explicit user instruction: `openspec archive add-develop-screen --yes`,
  then `openspec validate --specs`, commit (impl → docs → archive groups) and
  push with the pre-commit gate green.
