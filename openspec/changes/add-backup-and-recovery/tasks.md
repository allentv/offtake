# Tasks

## 1. Backup create

- [ ] 1.1 Add the `backup` command group (`src/offtake/cli_parser.py`, beside
  the `artifacts` group at line 251) with `create` dispatching to a new
  `src/offtake/cli_backup.py`, and implement the store-root walk + payload
  copy with `manifest.json` written only after a complete walk (design D2,
  D5) — and verify a test on a filesystem root asserts exit 0 and that every
  key, including `control-plane/` and `approvals/` keys, appears in the
  manifest with a matching sha256.
- [ ] 1.2 Parameterize the create test over the `s3://` backend (the suite
  already parameterizes filesystem vs `s3://` for artifacts), and verify the
  object-store run produces the same manifest contents and exit 0.
- [ ] 1.3 Make an unreachable store abort `create` with exit 2 and no
  manifest written, and verify a test with a refused connection asserts both
  (no manifest may claim a complete backup).

## 2. Restore

- [ ] 2.1 Implement `offtake backup restore` reading the manifest first and
  writing the payload through the existing whole-object write path (design
  D2), and verify a test restores a backup into an empty filesystem root
  with exit 0 and every manifest key present with its manifest checksum.
- [ ] 2.2 Add the overwrite protections (design D3): existing target keys
  abort with exit 2 and nothing written unless `--force`, and a missing or
  unreadable manifest exits 2 with the target untouched — and verify tests
  for all three paths (refused, forced replacement then verify passes,
  unusable backup).

## 3. Verification

- [ ] 3.1 Extract the audit hash-chain walk in `src/offtake/audit.py` to
  accept an explicit event location and reuse it from `audit.verify()`
  (design D4), and verify the existing `audit` verify scenarios pass
  unchanged (exit 0 intact, 1 broken, 2 unreadable).
- [ ] 3.2 Implement `offtake backup verify` (payload-vs-manifest by
  default, `--root` for a live store) with checksum completeness plus the
  chain walk, exiting 0/1/2 per spec, and verify tests covering: complete
  restore → 0 with verified key count; dropped key → 1 naming the key;
  intact objects with a broken chain → 1 naming the break; missing
  manifest → 2 with nothing reported verified.

## 4. Rehearsal

- [ ] 4.1 Add the end-to-end drill test (after
  `add-durable-control-plane-state` lands): populate roles, a machine
  credential, an approval decision, and audit events at a store root; back
  up; destroy the root; restore; verify — and assert exit 0, the same roles
  resolve, the credential authenticates, the approval reads as its recorded
  decision, and `offtake audit verify` exits 0. Parameterize over both
  backends and verify both runs pass.

## 5. Runbook and docs

- [ ] 5.1 Write `docs/backup-recovery.md` with the three restore
  procedures ending in their spec-named checks (store root → `offtake
  backup verify` + `offtake audit verify`; metadata database → healthy
  metadatabase + prior DAG runs listed; warehouse → built models queryable)
  plus the operator drill section mirroring task 4.1 with expected exit
  codes — and verify `mise run docs-build` passes.
- [ ] 5.2 Link the runbook from the `docs/kubernetes.md` "Persistence and
  backup boundary" section (line 263) without changing its scratch table,
  and add `offtake backup` to the `docs/architecture.md` command list near
  `artifacts ensure`/`push` — and verify `mise run docs-build` passes and
  the boundary's three dependencies match the runbook's three procedures.

## 6. Integration checks

- [ ] 6.1 Run `uv run ruff check && uv run pytest -q && uv run pyrefly
  check` and verify 0 errors / all tests pass.
- [ ] 6.2 Run `openspec validate add-backup-and-recovery --strict` and
  `openspec validate --specs`, and verify both pass.
- [ ] 6.3 Bring the compose stack up, populate state (grant a role, issue a
  credential, approve a run, emit an audit event), `offtake backup create`,
  `docker compose down -v` to destroy the durable volumes, restore,
  verify (exit 0), bring the stack back, and verify the pre-disaster state
  is served and `offtake audit verify` exits 0.

## Workflow follow-up

- On explicit user instruction: `openspec archive add-backup-and-recovery
  --yes`, then `openspec validate --specs`, commit (impl → docs → archive
  groups) and push with the pre-commit gate green.
