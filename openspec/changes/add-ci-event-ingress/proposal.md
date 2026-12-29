# Proposal

## Why

Offtake replicates dbt Cloud's CI parity, but one Cloud behavior has no
incoming path: Cloud receives Git-provider webhooks on PR open/push/close,
while Offtake today only has an outbound CLI (`offtake ci cleanup --pr <n>`)
that someone must remember to call. Without an ingress, ephemeral
`offtake_ci_<pr>` schemas leak after merged PRs and docs/ci.md has to offer
three hand-rolled wiring workarounds. A signed, versioned event endpoint gives
every CI system one stable contract to call, so merge-close cleanup becomes
automatic and PR events become durable state for run attribution and the
future audit trail.

## What Changes

- New `POST /api/events` endpoint on the control-plane JSON API: a versioned
  JSON envelope (`{v, type, id, occurred_at, payload}`) validated against a
  committed JSON Schema.
- Request authentication via HMAC-SHA256 signature header over a timestamped
  body, with a bounded timestamp/replay window; ONE per-project HMAC secret
  distributed to each CI system's own secret store (GitHub-webhook scheme).
  The server never knows or configures which CI vendor sends events — no
  adapter registry, no per-vendor config surface (explicit anti-goal).
  Rejections use the existing uniform error envelope.
- Event types `pr.opened`, `pr.pushed`, `pr.closed` carrying PR number,
  branch, commit, and project; unknown event types are rejected, unknown
  envelope versions are rejected with an explicit, forward-compatible rule.
- Idempotency by event `id`: a replayed delivery is detected and answered
  from the stored outcome without re-executing any side effect.
- `pr.closed` (merged) dispatches `offtake ci cleanup --pr <n>` and reports
  the CLI's exit-code contract (0/1/2) in the response; `pr.opened` /
  `pr.pushed` are recorded durably for run attribution.
- Event persistence under the artifact store root (new `_events/` segment),
  reusing the local/s3 store layout.
- Docs-level cross-reference only for wiring guidance: this change
  documents the sender-facing event contract (envelope, headers, signature
  recipe) and points docs/ci.md's "Cleanup on merge/close" at `POST /api/events`.
  The capability matrix (keyed on CI *capabilities*: can it POST on close?
  can it sign?), the nightly-sweep fallback, and the conforming-wrapper
  "wire cleanup on `pr.closed`" checklist are re-homed to
  `add-ci-runner-topology`'s `ci/runner-topology` capability — this change
  authors none of them and only references them (vendors appear in either
  place solely as prose examples).
- An in-process emission hook after successful event recording, so
  `add-audit-log` can persist events to the audit trail without this change
  defining audit storage.

## Capabilities

### New Capabilities

- `ci/events`: the CI event ingress — signed `POST /api/events` contract
  (envelope schema, signature/replay rules, version and unknown-type
  handling, idempotency), handler behavior per event type (merged-close
  schema cleanup, recording for attribution), and durable event storage.
  CI capability matrix, sweep fallback, and wrapper checklist are owned by
  `ci/runner-topology` (`add-ci-runner-topology`); this capability only
  receives their events.

### Modified Capabilities

(none — no existing spec's requirements change; docs/ci.md's wiring section
is documentation of this new capability, covered by `ci/events`.)

## Impact

- `src/offtake/webapi.py`: route dispatch gains `POST /api/events`; the
  request handler must read the POST body and signature headers (today it
  reads neither) and pass them to the router; `route_request` gains body/
  header parameters while staying socket-free.
- New event-ingress module (envelope validation, HMAC verification, event
  store, cleanup dispatch) plus a committed JSON Schema file shipped with the
  package — first external-wire schema under the JSON/Schema encoding policy.
- `src/offtake/artifacts.py`: helpers for the new `_events/` store segment.
- `docker-compose.yml` `ui-api` service: event secret env, writable artifact
  store and project/warehouse access so cleanup can run dbt (currently
  read-only mounts).
- New runtime dependency: a JSON Schema validator (`jsonschema`).
- `docs/ci.md`: sender-facing event-contract documentation plus a
  cross-reference from "Cleanup on merge/close" to `POST /api/events` and to
  `ci/runner-topology`'s capability matrix / nightly-sweep guidance — the
  matrix rewrite itself is `add-ci-runner-topology`'s task.
- Seam owners, unchanged by this change: `add-machine-credentials` (secret
  provisioning/rotation, machine token + scope mechanics), `add-rbac`
  (identity→roles resolution), `add-audit-log` (audit persistence of emitted
  events), `add-login` (human sessions), `add-ci-runner-topology` (`ci/runner-topology`:
  capability matrix, nightly-sweep fallback, conforming-wrapper checklist —
  referenced by name, never duplicated here).