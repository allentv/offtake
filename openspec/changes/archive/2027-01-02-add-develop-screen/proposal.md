# Proposal

## Why

The develop loop shipped API + CLI contracts only: `add-develop-preview` explicitly deferred a
`/develop` UI screen as a follow-up, and its design left the response-shape question open for the
screen ("single-shot vs streaming"). Four archived changes later, a developer who wants to
compile or preview a model still leaves the control plane for the terminal — the loop's third leg
is missing.

## What Changes

- Add a `/develop` screen to the control-plane UI: exact-name compile (compiled SQL), preview
  (rows table with the truncation marker), and freshness results — all through the existing
  endpoints, no new server surface.
- Add a client-side debounce-and-stale-guard around execution requests so typing or re-selecting
  cannot storm the bounded executor (it serializes per identity and times out at 60/120/120s).
- Document the screen's response handling: `ok:false` dbt failures render as data (inline error
  list), envelope failures (400/401/403/404/413/504) render via the existing error-status
  convention with retry.
- Resolve the deferred design question in the spec: the screen consumes the **single-shot**
  response contract as ratified (no streaming), keeping the 1 MiB preview cap and timeout bounds
  observable in the UI.
- No changes to `src/offtake/` — the endpoints, bounds, and permission gate are already ratified
  by `openspec/specs/develop/spec.md`.

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `develop` — add the screen requirement: route, the three actions with their bound display
  (rows/truncation/duration, compiled SQL, freshness results), error/data rendering split, and
  developer-role gating in the UI. The existing bounded JSON contract, identity freshness, and
  executor requirements are unchanged.
