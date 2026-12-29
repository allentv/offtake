# Tasks

Groundwork in tasks 1–3 landed before this change was formalized; they are
checked with their verify commands already satisfied (suite 120 passed,
bare `pyrefly check` → 0 errors). Tasks 4–5 remain.

## 1. Toolchain & config

- [x] 1.1 Add dev-group-only dependencies via uv: `pyrefly`, `hypothesis`,
  `types-PyYAML`. Verify: `uv sync --group dev` succeeds; `[project]
  dependencies` unchanged (still PyYAML + boto3).
- [x] 1.2 pyrefly configuration in `pyproject.toml` (`[tool.pyrefly]`,
  `project-includes = ["**/*.py*"]`) so scope changes only via tracked
  config (design D2). Verify: bare `uv run pyrefly check` exits 0 (0
  errors; warnings non-fatal per D6).
- [x] 1.3 Inline `pyrefly: ignore[missing-import]` on the three `airflow`
  imports in `src/offtake/orchestrators/airflow.py` (the only sanctioned
  suppression form, design D3). Verify: deleting one comment makes the
  check report that line (spot-checked in 5.2b).

## 2. Property suite

- [x] 2.1 `tests/test_properties.py`: fast hypothesis profile (design D4)
  and the three invariant groups — job-spec parsing, DAG render shape/args,
  profiles round-trip. Verify: `uv run pytest -q` → 120 passed in ~1s,
  offline.

## 3. Type-clean test suite

- [x] 3.1 Narrowing asserts in `tests/test_airflow_adapter.py` and
  `tests/test_dag_discovery.py` (assert `bash_command`/`loader` not None
  before use; no casts, no ignore comments in tests, no assertion values
  changed). Verify: `uv run pyrefly check tests` → 0 errors;
  `uv run pytest -q` → 120 passed.

## 4. Gate wiring & docs

- [ ] 4.1 Add the type check to `.woodpecker.yml`'s test step
  (`uv run pytest -q` then `uv run pyrefly check` — same commands and
  scope as local, per the `dev-environment` parity scenario). Verify:
  step commands byte-match the documented local gate.
- [ ] 4.2 Update `AGENTS.md`: Commands block gains `mise install`,
  `mise run setup`, `mise run check`; replace the "no separate
  lint/typecheck pipeline yet" sentence with the real gate (pytest +
  pyrefly, properties included); note pyrefly as THE type checker and the
  inline-suppression policy. Refresh README's testing/dev section if it
  repeats the old claim. Verify: `grep -ri "no .*typecheck"` finds no
  stale claim; commands in docs match `.woodpecker.yml` exactly.

## 5. Acceptance & gate

- [ ] 5.1 Fresh-provision scenario: from a clean checkout state, `mise
  install` provisions the pinned tools, then `mise run check` exits 0.
  Record exact commands + output.
- [ ] 5.2 Spec-scenario spot-checks, each with recorded output and the
  tree restored green afterwards: (a) introduce a deliberate type error →
  bare `pyrefly check` exits non-zero naming file/line → revert;
  (b) remove one airflow ignore comment → missing-import error at that
  line → restore; (c) temporarily make `parse_job_spec` coerce truthy
  `freshness` → the non-boolean-rejection property fails with a minimal
  counterexample → revert.
- [ ] 5.3 Integration gate: `uv run pytest -q`, `uv run pyrefly check`,
  `docker compose config -q`, and
  `openspec validate add-static-typing-property-testing --strict` all
  exit 0.

## Workflow follow-up

- Archive after review: `openspec archive add-static-typing-property-testing`
  (no capability overlaps with the other pending changes; archive order
  relative to them is free).
