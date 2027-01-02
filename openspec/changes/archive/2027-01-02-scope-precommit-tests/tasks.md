# Tasks

## 1. Selection helper

- [x] 1.1 Implement `.githooks/related-tests.sh` as a pure stdin→stdout
  mapping (changed paths in, selected `tests/test_*.py` paths out, `FULL`
  sentinel for the full-suite fallback per design D1/D3), executable and
  dependency-free. Verify: `sh -n .githooks/related-tests.sh` passes and
  `printf 'src/offtake/audit_store.py\n' | sh .githooks/related-tests.sh`
  prints the `tests/test_audit*.py` matches.
- [x] 1.2 Add `tests/test_related_tests.py` covering the rule against the
  live inventory: subpkg keys (`webapi`, `mcp`), first-segment keys
  (`audit_store`→`audit`, `cli_core`→`cli`, `orchestrators/airflow_api`→
  `airflow`), direct selection of changed `tests/test_*.py`, every
  full-suite trigger (zero-match key e.g. `src/offtake/oidc.py`,
  `tests/conftest.py`, a non-test file under `tests/`, `pyproject.toml`,
  `__init__.py`, a non-`.py` file under `src/`), and empty input → empty
  output. Verify: `uv run pytest tests/test_related_tests.py -q` passes.

## 2. Hook wiring

- [x] 2.1 Rewrite the pytest stage of `.githooks/pre-commit` to collect the
  working-tree change set (staged ∪ unstaged ∪ untracked paths, design D2),
  call the helper, and run one of: full suite (`FULL` sentinel), the
  selected paths, or a printed skip — keeping `-q -n 4 --dist loadfile`,
  pytest foreground, pyrefly background (design D4). Verify:
  `sh -n .githooks/pre-commit` passes and
  `uv run pytest tests/test_related_tests.py -q` still passes.
- [x] 2.2 Update the hook's header comment to document the scoped selection
  and the full-suite fallback. Verify: the comment names the helper, the
  fallback triggers, and the unchanged ruff/pyrefly full scopes.

## 3. Documentation

- [x] 3.1 Update every place that states the hook runs the full suite /
  same scopes (AGENTS.md gate paragraph; grep for "same three commands" and
  "full" near the hook) to the documented split: hook pytest scoped to
  related tests with full-suite fallback, `mise run check` and CI full.
  Verify: `grep -rn "same three commands" AGENTS.md` reflects the new
  wording and no doc still claims scope parity for pytest.

## 4. Integration verification

- [x] 4.1 Run the full gate after all edits. Verify: `mise run check`
  exits 0 (ruff full scope, full pytest, pyrefly).
- [x] 4.2 Acceptance on this repository: (a) stage only a docs file → hook
  prints the pytest-skip message and the commit proceeds; (b) stage a
  change to one module (e.g. `src/offtake/documents.py`) → hook prints and
  runs only the mapped test files; (c) stage `tests/conftest.py` → hook runs
  the full suite. Verify: observed hook output for each of the three cases
  (scratch commits, reverted afterwards).
- [x] 4.3 Confirm CI keeps the full suite. Verify:
  `grep -n "pytest" .woodpecker.yml .github/workflows/ci.yml` still show
  the unscoped `uv run pytest -q -n 4 --dist loadfile`.

## Workflow follow-up

- OpenSpec close-out (when the user starts the apply workflow): run the
  gate, then `openspec archive scope-precommit-tests --yes` (syncs the
  delta into `openspec/specs/git-hooks/spec.md`), then
  `openspec validate --specs`, commit in logical groups, push.
