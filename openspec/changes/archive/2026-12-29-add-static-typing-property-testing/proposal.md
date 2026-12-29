# Proposal

## Why

The repo's only quality gate is `uv run pytest`, which pins known examples —
not invariants over input spaces — and has no static type checking at all
(AGENTS.md: "no separate lint/typecheck pipeline yet"). Classes of defects
this invites are already visible: a status comparison written against
imagined lowercase artifact values passed every unit test until real
`freshness.json` files proved it dead. Property tests pin the invariants;
a type checker pins the contracts between modules; a mise-pinned toolchain
makes both reproducible on a fresh clone.

## What Changes

- **Static typing with pyrefly**: `pyrefly check` (Meta's type checker)
  becomes a zero-error gate over `src/offtake`, `tests/`, and `dags/`,
  configured in `pyproject.toml` (`[tool.pyrefly]`), running locally and as
  a CI step. Suppression policy: inline `pyrefly: ignore` comments at the
  exact site (today's three: the deliberately-absent `airflow` package),
  never global severity lowering.
- **Property-based testing with hypothesis**: a fast property suite
  (`tests/test_properties.py`) pinning invariants of the pure cores —
  job-spec parsing (determinism, no silent coercion, wholesale rejection of
  non-boolean flags, 5-field cron, duplicate names), the DAG render layer
  (task shape follows job flags exactly, build command carries precisely
  the job's declared arguments, docs task chained `all_success`), and
  profiles rendering (unknown target rejected, YAML round-trip).
- **Toolchain via mise**: `mise.toml` pins python/uv/node and exposes
  `setup` and `check` tasks; uv remains the package manager (uv.lock stays
  the single source for Python dependencies) — mise manages tools, not
  packages.
- **CI + docs**: `.woodpecker.yml` runs the same gate as local
  (`pytest` + `pyrefly check`); AGENTS.md's commands/gate sections updated
  so the documented gate matches the real one.

## Capabilities

### New Capabilities

- `static-type-checking` — the pyrefly gate: scope, zero-error invariant,
  suppression policy, local/CI parity.
- `property-testing` — hypothesis invariants over the pure cores, with a
  bounded fast profile so the suite stays seconds-fast and failures stay
  reproducible.
- `dev-environment` — reproducible toolchain: mise-pinned tools, uv-pinned
  packages, one documented gate command shared by local runs and CI.

### Modified Capabilities

- none (first specs for these areas; no existing spec changes).

## Impact

- Affected code: `pyproject.toml` + `uv.lock` (dev-group only: pyrefly,
  hypothesis, types-PyYAML), `mise.toml`, `.woodpecker.yml`, `AGENTS.md`,
  `tests/test_properties.py` (new), type-narrowing asserts in existing
  tests, inline ignore comments on the three `airflow` imports in
  `src/offtake/orchestrators/airflow.py`.
- Contracts untouched: CLI exit codes, job spec `version: 1`, D7 artifact
  layout; **no runtime dependencies added** (all new deps are dev-group).
- Out of scope: mypy/pyright (pyrefly chosen), lint/format tooling
  (ruff/black — separate change if wanted), type-checking third-party
  packages, making warnings fatal (recorded as a follow-up lever).
