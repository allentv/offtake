# Design

## Context

The guard (`src/offtake/webapi/guard.py`) is the single enforcement point:
one ordered sequence (bearer → device → session → permission) that raises 401
when `needs_session` and no identity resolved, then demands the declared
permission (undeclared → admin) for sessions, or a registry scope for
bearers. `GET /api/health/ready` is undeclared-by-design (admin for
sessions, `_READ_SCOPES` for bearers) and `GET /api/metrics` shares that
mapping; neither is in `PUBLIC_PATHS`. The readiness handler evaluates the
three dependency probes and answers 200 `ok`/`degraded` or 503 `unavailable`
with the full per-dependency body. The HA phase-2 chart (owned elsewhere)
probes exactly `GET /api/health/ready`, and a kubelet HTTP probe cannot
authenticate — see proposal.md for the motivation.

## Goals / Non-Goals

**Goals:**
- An unauthenticated `GET /api/health/ready` returns 200 (`ok`/`degraded`)
  or 503 (`unavailable`) — the only thing a kubelet HTTP probe consumes.
- Unauthenticated bodies carry the overall status only; authenticated
  callers keep the full per-dependency body.
- Every credential presented on that path keeps today's guard behavior
  (bad bearer → 401, unmapped scope → 403, non-admin session → 403).
- `GET /api/metrics` auth byte-for-byte unchanged.

**Non-Goals:**
- No new endpoint (no `/api/health/ready/probe`), no chart changes, no
  changes to the three probes' status semantics or to the metrics registry
  caching (D5).
- No change to `PUBLIC_PATHS`, `declared_permission`, or the scope registry.

## Decisions

**D1 — Carve the probe admission into the existing guard, not `PUBLIC_PATHS`.**
The guard's 401 branch gets one condition: the missing-identity rejection and
the session permission check are skipped only for `GET /api/health/ready`
with no identity. Alternatives considered:
- *Add the path to `PUBLIC_PATHS`*: simplest, but the guard then never
  consults the cookie, bearer, or device branches for it — an authenticated
  caller could no longer be distinguished (no tiered body), and the existing
  bearer read-scope mapping for readiness would become unreachable dead
  registry. Rejected.
- *A separate probe-only endpoint*: rejected — phase-2's chart already
  probes `/api/health/ready`; two endpoints would split the probe contract
  across paths and duplicate the evaluation.

**D2 — Tier the body on the guard-established identity.**
The guard always finishes with `request.state.identity` (session subject or
`None`); the readiness handler reads it via `seams.principal` and serves
`{"status": ...}` alone when it is `None`, the full
`{"status", "checks"}` otherwise. The plumbing supported this without
redesign, so the fallback (full body for everyone) was not needed. The
response model documents `checks` as optional to stay truthful about the
unauthenticated shape in OpenAPI.

**D3 — Metrics stay fully authenticated.**
Metrics is a Prometheus exposition of operational data (cardinality-bounded
but detail-rich); nothing about it is needed by a kubelet probe, so its
guard path, 401 rejection, and `_READ_SCOPES` bearer mapping are untouched.

**D4 — Unauthenticated admission never weakens credential handling.**
The carve-out applies only when no identity was resolved and no credential
branch raised: a present-but-failing bearer or device token still raises
before the carve-out is reachable, preserving the guard's
no-fall-through invariant.

**D5 — The spec delta REMOVED + ADDED-splits the combined requirement.**
`openspec validate --strict` refuses a MODIFIED block that drops a
scenario the current spec still has (scenario names are append-only
under MODIFIED), and ADDED+REMOVED of the same requirement name is a
conflict error — so "Readiness and metrics require authentication" is
REMOVED with reason/migration and re-expressed as two requirements:
"Readiness admits an unauthenticated orchestrator probe" (the probe
contract, replacing the dropped "rejected" scenario) and "Metrics
require authentication" (carrying the metrics scenario verbatim). This
also satisfies the one-behavior-per-requirement guidance.

## Risks / Trade-offs

- [Unauthenticated callers learn the overall status (`ok`/`degraded`/
  `unavailable`), which reveals rough dependency health.] → Accepted: the
  status code itself (200/503) is the contract and reveals the same
  information; the body adds only the coarse enum, never dependency names,
  endpoints, or error strings.
- [A request carrying a session cookie without admin permission still gets
  403 on readiness, so a "logged-in viewer" sees less than an anonymous
  probe.] → Existing behavior, unchanged by this design; the guard's
  permission sequence is untouched for every resolved identity.
- [Removing and re-adding requirements loses traceability to the old
  requirement block.] → The REMOVED block carries an explicit Reason and
  Migration naming both successors, and the metrics scenario moves
  unchanged into its own requirement — see design decision D5 for why a
  MODIFIED could not express this replacement.

## Migration Plan

Server-side only; no data or config migration. Rollback = revert the guard
and handler edits (spec delta rolls back with the change).

## Open Questions

None.
