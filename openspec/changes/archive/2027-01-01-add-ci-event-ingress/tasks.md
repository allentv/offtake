# Tasks

## 1. Envelope contract and dependencies

- [x] 1.1 Add the committed envelope JSON Schema at
  `src/offtake/schemas/event-envelope-v1.json` (requires `v`, `type`, `id`,
  `occurred_at`, `payload{pr,branch,commit,project}`, plus `payload.merged`
  when `type == "pr.closed"`), shipped as package data — verify with a unit
  test that it accepts a valid sample of each event type and rejects a
  missing-field and a missing-`merged` `pr.closed` payload.
- [x] 1.2 Add the pinned `jsonschema` runtime dependency to `pyproject.toml`
  and load the schema via `importlib.resources` — verify with a test that the
  packaged resource resolves from an installed (non-editable) import path.

## 2. Event store (`_events` segment)

- [x] 2.1 Add `_events/<project>/<event-id>.json` helpers to
  `src/offtake/artifacts.py` (write, read, exists) over both local-path and
  s3 roots, reusing the existing store root/env conventions — verify with
  unit tests covering local write/exists round-trip and the s3 key layout.
- [x] 2.2 Record payload: full envelope + `recorded_at` + action outcome
  (exit code) written only on success — verify with a test that a failed
  dispatch leaves no record and the id still exists-checks `False`.

## 3. Ingress processing pipeline

- [x] 3.1 Signature/timestamp verification (`X-Offtake-Timestamp`,
  `X-Offtake-Signature: sha256=<hex>` over `"<ts>.<body>"`,
  `OFFTAKE_EVENTS_SECRET`, ±300 s window, `compare_digest`, fail-closed when
  unconfigured) — verify with tests for valid, wrong-secret, missing-header,
  stale-timestamp, and no-secret-configured outcomes.
- [x] 3.2 Envelope validation, version rule (`v == 1` else
  `unsupported_version` naming the supported version, extra fields ignored),
  and unknown-type rejection (`unknown_event_type`) — verify with tests
  asserting each error-envelope code/status and that no record is written on
  rejection.
- [x] 3.3 Ordered pipeline wiring per design D4 (method → content-type →
  signature → schema → version/type → dedupe → dispatch → record → emit)
  returning `{"event_id", "duplicate", "action"?}` on success — verify with
  `route_request`-level tests asserting the full rejection taxonomy
  (`method_not_allowed`, `unsupported_media_type`, `invalid_signature`,
  `stale_timestamp`, `events_disabled`, `invalid_envelope`,
  `unsupported_version`, `unknown_event_type`) and the success body.

## 4. Web API plumbing and route

- [x] 4.1 Read the POST body (Content-Length bounded) and forward ingress
  headers through `route_request` (new optional `body`/`headers` params,
  socket-free) — verify with tests that existing routes are unchanged and a
  body-bearing request routes correctly.
- [x] 4.2 Register `POST /api/events` in `_route` with `method_not_allowed`
  on other methods — verify with router tests hitting the path with GET/POST.

## 5. Merged-close cleanup dispatch

- [x] 5.1 Dispatch `python -m offtake.cli ci cleanup --project
  <OFFTAKE_PROJECT_DIR> --pr <n>` synchronously for `pr.closed` +
  `merged: true`, reporting `action{kind: "schema_cleanup", exit_code}` on
  exit 0 — verify with a test stubbing the subprocess to exit 0 and asserting
  the 200 body.
- [x] 5.2 Non-zero cleanup exit → error envelope `action_failed` mentioning
  PR and exit code, id not consumed; `merged: false` → record only, no
  dispatch — verify with tests for both cases (stubbed exits 1 and 2).
- [x] 5.3 Compose `ui-api` prerequisites: project mount `:rw`, warehouse
  mount + `OFFTAKE_DUCKDB_PATH`, `OFFTAKE_ARTIFACTS_ROOT` +
  `AWS_ENDPOINT_URL`/credentials, writable store, `OFFTAKE_EVENTS_SECRET`
  passthrough — verify with `docker compose config` rendering the env/mounts
  and a container-level smoke that `offtake ci cleanup --pr 1` finds dbt.

## 6. Idempotency and audit seam

- [x] 6.1 Dedupe on event `id`: repeat delivery replays the stored outcome
  with `duplicate: true` and dispatches nothing — verify with a test that
  the second delivery records zero additional cleanup invocations.
- [x] 6.2 Audit-sink hook fired once per recorded event, exceptions logged
  and never propagated (no-sink behavior identical) — verify with tests for
  registered-sink, raising-sink, and no-sink cases.

## 7. Documentation: sender contract and cross-reference

- [x] 7.1 Document the event contract for senders (envelope fields, header
  names, `"<ts>.<body>"` signature recipe, ±300 s window,
  `OFFTAKE_EVENTS_SECRET`, error-envelope codes) and sketch the illustrative
  GitHub Actions `pull_request: closed` signing step — verify the recipe in
  the doc reproduces a passing delivery in a test fixture.
- [x] 7.2 Add a cross-reference in docs/ci.md's "Cleanup on merge/close"
  section pointing at `POST /api/events` for automatic merged-close cleanup
  and at `ci/runner-topology` (`add-ci-runner-topology`) for the capability
  matrix, nightly-sweep fallback, and wrapper checklist — verify the section
  links both targets and that no matrix rows, sweep recipe, or workaround
  rewrite is authored in this change (those belong to
  `add-ci-runner-topology`).

## 8. Integration verification

- [x] 8.1 End-to-end path: signed `pr.closed` (merged) delivery through
  `route_request` with a temp store and stubbed cleanup → 200 with
  `action.exit_code: 0`, record present, sink called once; immediate replay →
  `duplicate: true`, no second dispatch — verify by the passing test and a
  full `pytest` run of the new test modules.

## Workflow follow-up

- Archive the change after implementation and the project's review
  requirements are satisfied; verify the archived result (delta merged into
  `openspec/specs/ci/events/spec.md`).