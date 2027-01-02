# Design

## Context

The `/develop` screen ships with a plain exact-name text input
(`web/src/features/develop/DevelopScreen.tsx:90`, `#develop-node`) that
prefills from `?node=` (line 56) and feeds the three explicit actions.
Its archived design deferred autocomplete explicitly —
`openspec/changes/archive/2027-01-02-add-develop-screen/design.md:72-78`,
D4: *"autocomplete from `GET /api/catalog` — deferred as a follow-up: it
adds a cross-feature dependency and the server rejects anything but exact
names anyway, so a picker changes input ergonomics only."* Since then the
data-catalog capability has landed: `GET /api/catalog` is a ratified
contract (`openspec/specs/data-catalog/spec.md`, "Catalog API serves the
persisted catalog") serving one JSON body of relations keyed by
unique_id with `metadata.name/schema/type`, already consumed by the
Catalog screen through `useApi<CatalogResponse>` at
`web/src/features/catalog/CatalogScreen.tsx:16,72` and mapped by
`relationRows` (`web/src/features/catalog/types.ts:41`). The server-side
selector rule is unchanged and remains the only authority
(`openspec/specs/develop/spec.md:117-136`): exact name, ≤256 chars,
`invalid_selector` otherwise. This change answers D4's deferral.

## Goals / Non-Goals

**Goals:**

- Turn the node input into a combobox whose suggestions come from the
  existing catalog payload — pure ergonomics for discovering exact names.
- Zero change to submission semantics, server surface, and every existing
  develop-spec scenario (deep-link prefill, explicit-only execution,
  read-only actions).

**Non-Goals:**

- No server change: no new endpoint, no `GET /api/catalog` query
  parameters, no server-side filtering.
- No autocomplete for the freshness Source input (sources are not
  cataloged relations) and no redesign of the screen's layout or actions.
- No build/run controls (develop spec: "The Develop screen offers only
  read-only actions").
- No client-side validation that a name exists — a stale catalog must not
  be able to reject input the server would accept.

## Decisions

### D1: Client-only — reuse `GET /api/catalog` as-is

The catalog endpoint already returns every relation in one body and the
screen already lives in the same SPA session; filtering belongs client-side.
**Alternatives considered:** *new search endpoint or `?q=` parameter on
`/api/catalog`* — rejected: it would amend a ratified data-catalog
contract and add server work purely to move a `String.includes` filter,
while the payload is fetched whole by the Catalog screen anyway; *bypassing
to a new server route* — rejected: expands the API surface for zero
contract gain. The "cross-feature dependency" concern from D4 is accepted
deliberately: a types-only import from `features/catalog` (`CatalogResponse`,
`relationRows`) is the same reuse the proposal records, not a new coupling
pattern — features already share `web/src/app/` primitives.

### D2: One fetch per screen open, settled client-side filtering, cap 10

`useApi<CatalogResponse>("/api/catalog")` runs once per mount (the
`useApi` contract: single fetch without `refreshMs`,
`web/src/app/useApi.ts:44-47`); suggestions derive from that one payload.
Filtering runs after a 300 ms input settle — the same debounce already
proven in this repo (`VALIDATE_DEBOUNCE_MS`,
`web/src/features/jobs/NewJob.tsx:17`) — and the visible list is capped
at 10 entries, alphabetically ordered for deterministic keyboard
selection. **Alternatives considered:** *fetch per keystroke with server
filtering* — rejected with D1; *fetch on every dropdown open* — rejected:
re-downloads an unchanged payload; *lazy fetch on first focus* — rejected:
one extra state branch and re-render path to avoid a single GET that the
Catalog screen already makes on every visit, and a settled payload makes
filtering synchronous with typing.

### D3: Suggestions are relation names; the server stays the correctness backstop

Suggest `nodes[unique_id].metadata.name` — exactly what the Catalog
screen displays as its Name column — because the catalog artifact carries
warehouse relation metadata, not manifest node names. For nodes without
an alias these coincide with manifest names; under an alias they can
differ, in which case an accepted suggestion reaches the server and fails
exactly like a hand-typed wrong name (`not_found`, develop spec "Unknown
node"). **Alternative:** *deriving manifest names another way* — rejected:
no such data exists in the catalog payload or any other read API the
client can reach, so inventing a mapping would be guesswork; the exact-
name rule ("An exact node name — selection expressions and SQL are
rejected by the server", `DevelopScreen.tsx:97-99`) stays on screen as
the framing for what suggestions are.

### D4: Combobox mechanics: derived state, no execution coupling

The dropdown is derived state only: `onChange` sets React state (no
request — the existing scenario "Editing inputs does not execute" keeps
holding), selection is `setNode(name)` plus close, and requests happen
only where they happen today — the three `type="button"` action buttons
(`DevelopScreen.tsx:140-152`). Keyboard: ArrowDown/ArrowUp move the
highlight, Enter accepts only while open, Escape closes without touching
the input; blur closes without selecting (selection via pointer uses the
option's own press, so a click never races the blur). Accessibility uses
the ARIA combobox pattern (`role="combobox"`, `aria-expanded`,
`aria-controls`, `aria-activedescendant`, listbox/options) — `aria-expanded`
is already used in this codebase
(`web/src/features/runs/NodeResultsSection.tsx:94`). No new dependency is
added (react-conventions: new deps are a design decision).

### D5: Degradation is silent; errors keep their one home

No catalog (404 envelope) or a failed fetch → no dropdown, input behaves
as today. The develop screen treats the catalog payload as optional data
— the same "absent data is not an error" stance the develop spec already
takes for `results: null`, and consistent with the data-catalog spec,
which puts the 404 handling and "run a build" explanation on the Catalog
screen (`CatalogScreen.tsx:18-21`). **Alternative:** *render the catalog
error through `ErrorNotice` on `/develop`* — rejected: it would replace
or interrupt the screen over a feature that only assists input, and would
duplicate an error the Catalog screen already owns. A 401/403 on the
catalog GET degrades the same way; execution actions still surface their
own envelopes per the existing error-handling requirement.

## Risks / Trade-offs

- [Relation name ≠ manifest node name under an alias] → accepted per D3;
  the server's `not_found`/`invalid_selector` envelopes remain the
  authority and the helper text never promises suggestions are submit-
  table, only that submission is exact-name.
- [Catalog fetched on mount even if the input is never touched] → one
  bounded GET per screen visit, same payload the Catalog screen loads;
  accepted per D2 over lazy-fetch complexity.
- [Cross-feature import (`features/catalog` → used by `features/develop`)]
  → types/helper-only, no catalog behavior changes; a future catalog
  refactor must keep `relationRows`'s shape, which the Catalog screen
  itself depends on.
- [Dropdown a11y/keyboard regressions] → combobox pattern with the
  scenario-covered keyboard contract; tests assert user-visible behavior
  (suggestion shown, selection fills input, no request sent), per
  react-conventions.
- [500-line file budget] → the combobox lives in its own file under
  `web/src/features/develop/`; `DevelopScreen.tsx` (172 lines today) only
  wires it.

## Migration Plan

Pure client change: deploy is the normal `web` build (`pnpm build` →
static assets behind the proxy). No server, data, or contract changes;
rollback = revert the commits.

## Open Questions

None — suggestion ordering (alphabetical), match flavor
(case-insensitive prefix), and the fetch/degradation strategy are decided
in D2–D5.
