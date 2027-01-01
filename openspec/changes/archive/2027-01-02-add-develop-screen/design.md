# Design

## Context

The three `/api/develop/*` endpoints, their bounds, and the developer-role
gate are ratified in `openspec/specs/develop/spec.md`; the CLI (`offtake
develop compile|preview`) already consumes them as a thin HTTP caller. The
web app is a React SPA under `web/src` with per-feature modules
(`features/jobs`, `features/runs`, …), shared primitives in `web/src/app/`
(`ErrorNotice` with retry, `DataTable`, `StatusChip`, `useApi`, `apiPost`),
route handles feeding the breadcrumb, and the established error convention
that screens own their errors. `docs/ui.md` already carries the endpoint
rows (lines for compile/preview/freshness) — only the screen row is missing.
`add-develop-preview` deferred the screen and, with it, the response-shape
question for UI consumption.

## Goals / Non-Goals

**Goals:**

- One `/develop` screen that exercises the ratified contracts end to end,
  including their failure shapes (structured dbt errors vs envelopes).
- Resolve the deferred question: the screen consumes the **single-shot**
  contract; no new transport, no server change.
- Bound-safe client behavior: no request storms against the serialized,
  slot-limited executor.

**Non-Goals:**

- No changes under `src/offtake/` — endpoints, bounds, permissions, and the
  64 KiB/1 MiB caps are already specified and implemented.
- No streaming/SSE/WebSocket of results (see D1).
- No catalog-driven node picker or autocomplete (see D4); no build/run
  controls anywhere (spec'd).
- No client-side role-based control disabling (see D5).

## Decisions

### D1: Single-shot response consumption (resolves the deferred open question)

The screen issues one request and renders the bounded response when it
arrives, showing a pending state meanwhile. **Alternatives considered:**
*SSE/WebSocket streaming of preview rows* — rejected: it would add a server
transport surface (amending a ratified spec), the 1 MiB byte cap already
bounds the payload, and the CLI contract is single-shot; streaming buys
perceived latency only for payloads the cap keeps small. *Polling for
executor slot position* — rejected: no such endpoint exists and inventing
one is server work this change explicitly avoids.

### D2: Feature module mirroring `features/jobs`

New `web/src/features/develop/` with `routes.tsx`, `DevelopScreen.tsx`,
and tests; the route registers in `app/router.tsx` as a static sibling of
`/data-sources` (`handle: { crumb: "Develop" }`), and the nav entry sits in
the middle navigation group beside Data sources / Lineage / Catalog in both
desktop and compact bars. **Alternative:** extending an existing feature —
rejected; every screen owns a feature module per react-conventions.

### D3: Per-action state with latest-wins supersede

Each of the three actions owns `{pending, result, envelope}` state. Starting
an action aborts the previous in-flight request of the same action
(`AbortController`); only the latest request's outcome may write state, so a
stale response can never clobber a newer result. Aborts are client-side
only: the server keeps executing until its own bound, which the per-identity
serialization already tolerates. Typing the node name or limit touches no
request — execution is explicit per spec. **Alternatives considered:**
debounce-driven auto-execute — rejected by the spec (explicit action only);
a shared reducer keyed by request id — equivalent, but per-action state is
simpler for three independent buttons.

### D4: Exact-name text input, `?node=` prefill

A plain text input for the exact manifest name (what the server accepts and
the CLI takes), prefilled from `?node=` so other screens can deep-link later.
**Alternative:** autocomplete from `GET /api/catalog` — deferred as a
follow-up: it adds a cross-feature dependency and the server rejects
anything but exact names anyway, so a picker changes input ergonomics only.

### D5: No client-side role gating; 403 renders through `ErrorNotice`

The `Session` type carries `subject`/`method` only, and the spec's invariant
is *fresh server-side resolution per request*. The screen renders for any
authenticated user; a below-developer attempt shows the 403 envelope via the
existing `ErrorNotice` + Retry. **Alternative:** extend `Session` with
`roles` and disable buttons — rejected: duplicates authorization in the
client for cosmetic gain, and a stale client role would disagree with the
fresh server resolution the spec mandates.

### D6: Result rendering reuses shared primitives

Compiled SQL in a `CopyBlock`-style block (pattern proven in NewJob);
preview rows via `DataTable` over the union of keys from returned rows
(columns are node-dependent and unknown upfront); truncation marker beside
`row_count`; freshness statuses via `StatusChip` (pass/warn/error);
dbt `ok:false` errors rendered as the action's result list (node +
message), distinct from `ErrorNotice`, which is reserved for envelopes.

## Risks / Trade-offs

- [Long pending window (up to 120s) with no streaming feedback] → pending
  state states the running bound explicitly; 504 renders as a retryable
  timeout; no auto-retry that would re-queue behind the executor slot.
- [Client abort leaves the server execution running to its bound] →
  acceptable: slots are bounded server-side and identity serialization
  already queues same-user work; the user's retry simply waits its turn.
- [Heterogeneous preview columns] → union-of-keys table; if the row set is
  empty, render the existing empty state rather than a blank table.
- [403 surfaces only on attempt for viewers] → consistent with every other
  action in the app (run, approve); the server never executes.

## Migration Plan

Pure addition; deploy is the normal `web` build (`pnpm build` → static
assets behind the proxy). Rollback = revert the commits; no data, no server,
no contract changes.

## Open Questions

None — the deferred single-shot-vs-streaming question is resolved in D1.
