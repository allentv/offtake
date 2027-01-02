# Tasks

## 1. Catalog-backed suggestion data

- [ ] 1.1 Fetch the catalog once per Develop screen mount with
  `useApi<CatalogResponse>("/api/catalog")` and derive relation names via
  `relationRows` from `web/src/features/catalog/types.ts` — verify with a
  stubbed-fetch test: exactly one GET per screen mount and the names come
  from the stubbed payload
- [ ] 1.2 Treat a 404 envelope or failed catalog fetch as absence of
  suggestions, with no error surface added to the screen — verify with a
  test where the catalog stub answers the 404 error envelope: the node
  input prefills and accepts text exactly as before, no dropdown appears,
  and no `ErrorNotice` renders from the catalog load

## 2. Node-name combobox

- [ ] 2.1 Add a feature-local combobox component under
  `web/src/features/develop/` (own file, ARIA combobox roles,
  case-insensitive prefix match on the settled input, 300 ms settle
  debounce, alphabetical order, cap of 10 suggestions) — verify with
  fake-timer tests: typing part of a catalog name then advancing past the
  settle window shows ≤10 matching suggestions, continuous typing updates
  the list only after the settle window, and text with no match shows no
  dropdown
- [ ] 2.2 Implement pointer and keyboard selection/dismissal (Arrow
  Down/Up move the highlight, Enter fills the input with the highlighted
  exact name and closes, Escape closes leaving the input unchanged, blur
  closes without selecting) — verify with tests asserting each key's
  observable outcome and that selection sends no request and leaves the
  URL unchanged
- [ ] 2.3 Wire the combobox onto `#develop-node` in
  `DevelopScreen.tsx`, keeping the label, the exact-name helper text,
  the `?node=` prefill, and explicit-only execution intact — verify by
  updating/running `DevelopScreen.test.tsx`: existing scenarios
  ("Deep link preselects the node", "Editing inputs does not execute",
  action/error suites) still pass, plus a new assertion that a suggestion
  accepted from the dropdown is submitted verbatim by Compile/Preview
  and that opening/navigating the dropdown never triggers a request

## 3. Integration checks

- [ ] 3.1 Scoped verification of the touched features: `cd web && mise
  exec -- pnpm exec vitest run src/features/develop src/features/catalog`
  passes and `mise exec -- pnpm exec tsc --noEmit` is clean
- [ ] 3.2 Repo-wide gates for the budget and bundle: `mise exec -- pnpm
  test`, `mise exec -- pnpm build`, and `python tests/test_file_lengths.py`
  confirm every touched `web/src` file stays under 500 lines

## Workflow follow-up

- Apply the change (`openspec apply add-catalog-autocomplete`) on an
  explicit go-ahead; archive and commit per the repo's OpenSpec process
  only on explicit user instruction.
