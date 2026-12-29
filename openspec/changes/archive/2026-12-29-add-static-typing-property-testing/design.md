# Design

## Context

See proposal.md for motivation. What shapes the approach:

- Python ≥ 3.11, stdlib-first, only runtime deps PyYAML + boto3; every new
  tool here is **dev-group only**.
- The gate today is `uv run pytest`; AGENTS.md explicitly records that no
  lint/typecheck pipeline exists — this change creates the first one.
- The pure cores (jobspec parsing, `render_dag`, profiles rendering) are
  already side-effect-free and unit-tested; they are the natural surface
  for generated-input properties.
- Three deliberate `airflow` imports exist inside `build_dag` (lazy, the
  only place Airflow is imported); `airflow` is never installed in the dev
  venv by policy, so type resolution there must be suppressed narrowly.
- Tooling decisions fixed by the user: **pyrefly** for static checks,
  **mise** for tool management.

## Goals / Non-Goals

**Goals:**

- One command runs the whole gate locally and in CI, identical scopes.
- Zero-error type invariant with visible, per-site suppressions.
- Properties that fail for the right reason (contract violations), not
  for incidental implementation details.
- Suite stays seconds-fast — a gate nobody waits on.

**Non-Goals:**

- Lint/format tooling (ruff/black) — separate change if wanted.
- Type-checking tests into strictness beyond current value? No — tests ARE
  in scope (they caught 20 real narrowing gaps during this change).
- Making warnings fatal (6 remain, e.g. `boto3.exceptions` implicit
  import) — recorded as a follow-up lever, not this change.
- Adopting mise inside CI images (see D5).

## Decisions

### D1: pyrefly as the single static checker

pyrefly (Meta) over mypy or pyright: fastest feedback loop, config lives
natively in `pyproject.toml` (`[tool.pyrefly]`), one tool instead of two,
and no pre-existing mypy/pyright config to migrate. User-selected.

### D2: Gate scope = `src/offtake` + `tests` + `dags`

All first-party Python is checked; `project-includes = ["**/*.py*"]` in
config, CI and docs invoke the bare `pyrefly check` (no path arguments) so
scope can only change through the tracked config, not through a command
someone forgets to update. `.venv` and build outputs are excluded by
pyrefly's project detection.

### D3: Suppression policy — inline, per-site, explainable

The only sanctioned suppression form is `# pyrefly: ignore[<rule>]` on the
exact line, used today on the three `airflow` imports (package
intentionally absent from the dev venv — tests assert render functions
work *without* Airflow installed). No `error-severity` downgrades, no
path exclusions to go green: those are config diffs with review weight
equal to code. Enforced by review, encoded in the spec's scenarios.

### D4: Property suite shape

- One file, `tests/test_properties.py`, grouped by subject (spec/render/
  profiles) so each property sits next to the invariant it pins.
- Registered hypothesis profile `fast` (max_examples 50, deadline off,
  `too_slow` suppressed) — the AGENTS.md "tests run in seconds" rule wins
  over example count; failures shrink to minimal counterexamples and are
  replayed from hypothesis's database on rerun (reproducibility spec
  scenario).
- **Strategy hygiene as a correctness feature:** generated identifiers
  exclude whitespace/control/quote/backslash characters, and generated
  `select` values exclude leading dashes — otherwise properties would fail
  on quoting artifacts rather than on the invariant under test (a lesson
  from this repo's own history: fixtures that imagined input shapes).
- Properties assert contract-level facts (flag present iff field set;
  subsequence of declared args) rather than literal full command strings —
  full-string assertions belong to the existing example tests and would
  make properties brittle to benign refactors.
- The `defer` path is excluded from the build-command property: `_build
  _command` legitimately strips `--defer` when no prod manifest exists
  (spec'd degradation, already example-tested).

### D5: mise for tools, uv for packages; CI keeps images

`mise.toml` pins python 3.13, uv, node 22 and defines `setup` + `check`
tasks. Packages stay in `pyproject.toml`/`uv.lock` — two sources of truth
would drift. CI does **not** adopt mise: Woodpecker steps run pinned
images (`python:3.12-slim` etc.), which independently proves the ≥3.11
floor on a second interpreter. Parity is achieved at the *command* level
(same `pytest -q` + `pyrefly check` invocations, per the dev-environment
spec), not the provisioner level — containers and mise are different
mechanisms serving the same pins.

### D6: Warnings visible but non-fatal

Six warnings remain (implicit `boto3.exceptions` import, etc.): they
surface in every run but don't fail the gate (`errors` only). Rationale:
warning-cleanup is independent work; folding it in would balloon this
change. Lever recorded in tasks as an optional follow-up, not silently
ignored.

## Risks / Trade-offs

- [Hypothesis adds ~1s to the suite] → measured at 1.16s total for 120
  tests; the fast profile caps growth.
- [Properties over-fitting implementation] → D4's contract-level rule;
  review check: each property must fail only on behavior the specs call
  out.
- [pyrefly is young; rule names/behavior may shift] → pinned in uv.lock;
  gate command is stable, config is 5 lines.
- [Contributors without mise] → mise is optional: `uv sync --group dev`
  + the two commands still work; mise adds reproducibility, not a
  requirement.
- [Inline ignores rotting into hiding real errors] → policy (D3) confines
  them to imports of intentionally-absent packages; each is one line,
  visible in review.

## Migration Plan

Additive: dev-group deps, one config block, one new test file, narrowing
asserts in existing tests (no assertion values changed), one CI step, doc
updates. Rollback = remove the config block and CI step; nothing
production-facing reads any of it. Current working tree already contains
the groundwork (deps, config, mise.toml, properties, narrowing) — apply
phase reconciles tasks against it rather than redoing it.

## Open Questions

- Whether to adopt mise in CI later for closer parity (currently D5 says
  no; revisit if image/command drift ever bites).
- Whether warnings go fatal in a follow-up change once the six current
  warnings are cleared.
