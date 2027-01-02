# Tasks

## 1. Store helper

- [x] 1.1 Add a dual-backend document helper beside `artifacts.py` (`get`/`put`/`delete`/`list` over `<root>/…` keys, filesystem → atomic temp-file + `os.replace`, `s3://` → one `put_object`), and verify a test parameterized over both backends round-trips a document through each primitive.
- [x] 1.2 Make the helper distinguish an absent key (returns `None`) from an unreachable store (raises `ArtifactStoreError`), and verify tests for both paths — a missing key is a clean miss and a refused connection raises.
- [x] 1.3 Document in `docs/architecture.md` that the artifact store root now also serves control-plane operational state, naming the `control-plane/` prefix and the two backends, and verify `mise run docs-build` passes.

## 2. Coordination flows

- [x] 2.1 Route approval records through the helper at `approvals/<run_id>.json` (dropping the `ARTIFACTS_MOUNT` default), and verify the existing `prod-apply` approval tests pass against a filesystem root plus new tests covering an `s3://` root.
- [x] 2.2 Create the approval record at run creation on every trigger path so the gate only reads, keeping the lazy create only as a fallback for a missing record, and verify a test where a decision recorded by one process is observed as `approved` by the gate reading through a different handle to the same root.
- [x] 2.3 Move CI staging off `OFFTAKE_CI_MOUNT` onto the store root, and verify a test stages a run's files through the helper on both backends with the worker able to read them back.

## 3. Identity stores

- [x] 3.1 Move role assignments, device grants, and machine credentials onto the helper at `control-plane/roles.json`, `devices.json`, and `credentials.json`, keeping the existing env-var overrides (path or `s3://` URI), and verify the existing `authorization`, `dev-proxy`, and `machine-identity` suites pass unchanged on a filesystem override.
- [x] 3.2 Make role and credential reads fail closed — an unreachable store propagates to the existing 503 `store_unavailable` envelope rather than an empty map, and verify tests asserting 503 with no authorization granted when the store refuses the connection, alongside unchanged 404/empty behavior when the key is absent.
- [x] 3.3 Verify each store survives process replacement: write roles, a device grant, and a credential; re-instantiate the store against the same root; assert all three read back identical.

## 4. Audit trail

- [x] 4.1 Persist audit events as one object per event under `control-plane/audit/`, preserving `seq`, timestamps, and the previous-hash chain, and verify `offtake audit verify` reports an unbroken chain over events written through the new store on both backends.
- [x] 4.2 Adapt query (filters, ordering, pagination), age retention sweep, and startup sweep to the object backend, and verify tests for filtering by actor/action/age, page boundaries, and that a sweep deletes only events older than the window.
- [x] 4.3 Verify an invalid event is still rejected before persistence and that a schema-valid event round-trips byte-identical through the store.

## 5. Migration and deployment wiring

- [x] 5.1 Add the one-shot boot bootstrap that copies a legacy local store into the store only when its key is absent, and verify a test where pre-existing local data is present after a start against an empty store, an existing store key is never overwritten, and a second start changes nothing.
- [x] 5.2 Retire the coordination mounts in `docker-compose.yml` once approvals and CI staging read the store, and verify `docker compose config -q` passes with `./volumes/artifacts` no longer shared between `ui-api` and `airflow`.
- [x] 5.3 Remove the "Known k8s difference" paragraph from `docs/kubernetes.md`, keep the persistence/backup boundary table accurate for the caches that stay local, and verify `mise run docs-build` passes.
- [x] 5.4 Update `docs/authorization.md` and `docs/authentication.md` for where the role and credential stores live (root-derived, env-var override), and verify `mise run docs-build` passes.

## 6. Integration checks

- [x] 6.1 Run `uv run ruff check && uv run pytest -q && uv run pyrefly check` and verify 0 errors / all tests pass.
- [x] 6.2 Run `cd web && pnpm test && pnpm build` and verify green (tsc + vite).
- [x] 6.3 Run `openspec validate add-durable-control-plane-state --strict` and `openspec validate --specs`, and verify both pass.
- [x] 6.4 Bring the compose stack up, grant a role, issue a credential, approve a run, emit an audit event, restart `ui-api`, and verify all four survive and the approved run's gate reads it as approved.

## Workflow follow-up

- On explicit user instruction: `openspec archive add-durable-control-plane-state --yes`,
  then `openspec validate --specs`, commit (impl → docs → archive groups) and
  push with the pre-commit gate green.
