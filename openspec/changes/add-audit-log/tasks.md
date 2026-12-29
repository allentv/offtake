# Tasks

## 1. Event contract and emission seam

- [ ] 1.1 Commit `src/offtake/schemas/audit-event.v1.json` (draft 2020-12,
  closed shape: the eight top-level fields, `v` const 1, UUID `id` pattern,
  fixed-precision UTC `ts` pattern, `<kind>:<id>` `target` pattern, actor
  and outcome enums, `action` enum = the spec's catalog). Add the
  `jsonschema` runtime dependency to `pyproject.toml` **only if**
  `add-ci-event-ingress` has not already added it (one line either way).
  Verify: `uv run pytest tests/test_audit.py -q` — a test validating one
  well-formed example event per catalog action against the committed
  schema passes, and an example with an unknown action/actor type fails.
- [ ] 1.2 Implement `src/offtake/audit.py`: keyword-only
  `emit(identity, actor_type, action, target, outcome, detail=None) -> None`
  that validates against the schema (invalid ⇒ error log, no write),
  normalizes `ts` to `…Z` microseconds UTC, computes the sha256 chain
  (`prev_hash + "\n" + canonical JSON`), and appends — never raising on
  validation or I/O failure. Verify: tests in `tests/test_audit.py` cover
  persisted-event shape (all eight fields, contiguous chain), invalid event
  logged and not written, store-unwritable (unwritable dir) logged without
  raising, and `since`-comparable fixed-precision timestamps.

## 2. Store, retention, and verification

- [ ] 2.1 Implement the store behind `OFFTAKE_AUDIT_DB` (default
  `volumes/audit/offtake-audit.db`, parent dir created on demand):
  INSERT-only table per design D4, WAL, process-wide write lock, read-only
  opens for readers. Verify: tests with a tmp-path store cover first-run
  creation, append across calls, and that no code path updates or deletes
  an individual row by id.
- [ ] 2.2 Implement retention (`OFFTAKE_AUDIT_RETENTION_DAYS`, unset/`0` =
  keep indefinitely): cutoff applied on every read plus an age-only sweep
  at startup and every 24h. Verify: tests show the default returns an
  arbitrarily old event, and with a positive value events past the age are
  absent from queries while the same store with retention unset keeps them.
- [ ] 2.3 Add `offtake audit verify` to `src/offtake/cli.py` (walk `seq`
  order, recompute hashes, check contiguity; read-only). Verify: tests
  assert exit `0` on an intact store, `1` after an out-of-band row edit and
  after deleting the trailing row, `2` on a missing store, and
  `uv run offtake audit verify --help` prints the command.

## 3. Query API

- [ ] 3.1 Add `GET /api/audit` to the `webapi.py` route table: response
  `{"events": [...], "next_cursor": string|null}`, filters `actor`,
  `action`, `since` (AND semantics), unknown params ignored, malformed
  value → `400` `invalid_query` in the uniform envelope, non-GET → `405`,
  empty store → `200` with `[]`/`null`. Verify: tests in
  `tests/test_webapi_audit.py` cover filtered results, the 400/405 codes,
  and the empty-store response.
- [ ] 3.2 Implement keyset pagination: `limit` default 50, range 1–500
  (else `400`), newest-first order, `cursor` = opaque continuation,
  `next_cursor: null` when exhausted. Verify: tests page through >1 page
  with no repeats or gaps and assert pages stay stable when a new event is
  appended between requests.
- [ ] 3.3 Wire the route into `add-rbac`'s permission mapping as admin-class
  (401/403 behavior itself comes from the login guard and RBAC
  middleware). Verify: integration test asserts `viewer`/`developer` → 403,
  unauthenticated → 401, `admin` → 200 on `GET /api/audit`.

## 4. Emission wiring owned by this change

- [ ] 4.1 Emit from the existing trigger/rerun routes in `webapi.py`
  (`_trigger_job`, `_rerun`): actor = the request's authenticated
  principal when the auth seam provides one, else
  `system`/`control-plane`; `run.trigger` target `job:<name>` (detail: run
  id), `run.rerun` target `run:<id>`; `outcome: failure` events on
  rejected requests (unknown job/run). Verify: tests assert one event per
  trigger/rerun with the actor carried through, and a failure event on a
  404 trigger, while the API response shape is unchanged.
- [ ] 4.2 Publish the seam for owning changes: keep `emit`'s signature as
  specified in design D3 and add a catalog-driven test listing every
  action emitted by this change's own call sites (`run.trigger`,
  `run.rerun`) validating against the committed schema. Verify:
  `uv run pytest tests/test_audit.py tests/test_webapi_audit.py -q` green.

## 5. Packaging, docs, and the gate

- [ ] 5.1 Wire `docker-compose.yml`: `OFFTAKE_AUDIT_DB:
  /workspace/audit/audit.db` plus a writable
  `./volumes/audit:/workspace/audit` mount on `ui-api`. Verify:
  `docker compose config -q` and the env row appears in the rendered
  config.
- [ ] 5.2 Document the capability where the repo documents these surfaces:
  env vars (`OFFTAKE_AUDIT_DB`, `OFFTAKE_AUDIT_RETENTION_DAYS`) and
  `offtake audit verify` in `docs/architecture.md`; the `GET /api/audit`
  route in `docs/ui.md`'s route table. Verify: the documented commands run
  as written locally (`OFFTAKE_AUDIT_DB=$(mktemp -u) uv run offtake
  audit verify` → exit 2 on missing store, then re-run after one emission).
- [ ] 5.3 Full gate green after the last change: `mise run check`
  (`uv run ruff check && uv run pytest -q && uv run pyrefly check`).

## Workflow follow-up

- Owning changes hook their emissions against this contract as they land:
  `add-login` (auth.login), `add-rbac` (authz.denied, role.assign/revoke),
  `add-machine-credentials` (credential.*), `add-dev-proxy`
  (device.grant/revoke), `add-prod-apply-approval` (apply.*),
  `add-ci-event-ingress` (event.receive), settings changes
  (settings.update at their first mutation).
- Audit UI screen, SIEM/webhook export, alerting on audit events, and
  forensic reporting are future triggers — out of this change.
- Archive the change after review.