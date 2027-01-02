# Proposal

## Why

The `/develop` screen's node input is a bare exact-name text field, so users
must know manifest names verbatim — the deferred follow-up from
`add-develop-screen` (design D4,
`openspec/changes/archive/2027-01-02-add-develop-screen/design.md:72-78`)
explicitly deferred catalog autocomplete as a follow-up. The catalog it
would draw from now ships: `GET /api/catalog` is ratified
(`openspec/specs/data-catalog/spec.md`, "Catalog API serves the persisted
catalog") and already consumed by the Catalog screen
(`web/src/features/catalog/CatalogScreen.tsx:16,72`), so the ergonomic gap
can close with no server work.

## What Changes

- The Develop screen's node-name input (`#develop-node`,
  `web/src/features/develop/DevelopScreen.tsx:90`) gains a suggestion
  dropdown fed client-side from `GET /api/catalog` relation names.
- Suggestions are fetched once per screen mount (single GET, same payload
  the Catalog screen uses), filtered in the browser after a 300 ms input
  debounce (matching `VALIDATE_DEBOUNCE_MS` in
  `web/src/features/jobs/NewJob.tsx:17`), capped at 10 items, with
  arrow-key/Enter/Escape selection and mouse selection.
- No catalog (404 envelope) or a failed catalog fetch degrades silently to
  today's plain input — no new error surface on the Develop screen; a
  filtered-to-empty suggestion list simply shows no dropdown.
- **Nothing changes about what can be submitted**: the dropdown only
  fills the input with an exact catalog name; the server's exact-name
  rule (`invalid_selector`, 256-char cap, spec
  `openspec/specs/develop/spec.md:117-136`) stays the only validation
  authority, and the existing helper text saying so stays.
- `?node=` deep-link prefill, explicit-only execution, and every existing
  Develop screen scenario remain untouched.
- **No server change**: `GET /api/catalog` already returns every relation
  in one JSON body (data-catalog spec, requirement "Catalog API serves the
  persisted catalog"); no query/filter parameter is added — filtering is
  client-side.

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `develop` — adds one requirement covering the node-name autocomplete's
  data source, interaction behavior, degradation, and its invariant that
  submission stays exact-name-only.

## Impact

- `web/src/features/develop/` — `DevelopScreen.tsx` (input → suggestion
  combobox), a small feature-local autocomplete helper/hook, and
  `DevelopScreen.test.tsx` additions; the file-length budget
  (500 lines, `tests/test_file_lengths.py`) may require splitting the
  screen's form into a subcomponent.
- `web/src/features/catalog/` — read-only reuse of its types/helpers
  (`relationRows`, `web/src/features/catalog/types.ts:41`); no behavior
  change to the Catalog screen itself.
- Server (`src/offtake/`), `GET /api/catalog` contract, and the develop
  endpoints: unchanged.
