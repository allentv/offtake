# linting Specification

## Purpose

Make static linting part of the merge gate: ruff reports zero errors over
first-party Python locally, in the pre-commit hook, and in CI, with
suppressions that stay per-site and visible.

## Requirements

### Requirement: Lint check reports zero errors

The project SHALL lint with `uv run ruff check`, configured in
`pyproject.toml` (`line-length = 120`, `target-version = "py311"`, ruff's
default rule set), over first-party Python. The check SHALL exit non-zero
naming file, line, and rule whenever a violation exists; a clean tree
exits 0. ruff SHALL be a dev-group-only dependency — installing without
the dev group SHALL NOT gain it.

#### Scenario: A lint violation fails the gate

- **WHEN** a change introduces a lint violation (e.g. an unsorted import
  block)
- **THEN** `uv run ruff check` exits non-zero and names the file, line,
  and rule

#### Scenario: Clean tree passes

- **WHEN** the working tree contains no lint violations
- **THEN** `uv run ruff check` exits 0

#### Scenario: Runtime dependency set unchanged

- **WHEN** the project is installed without the dev group
- **THEN** ruff is not present in the environment

### Requirement: Lint suppressions are explicit and per-site

Lint errors SHALL be suppressible only by an inline `# noqa: <rule>`
comment on the exact line that triggers it, carrying a justification when
the reason is not self-evident. The configuration SHALL NOT disable rules
or narrow the checked scope to reach a green gate — a `select`/rule
disable in `pyproject.toml` is a tracked config diff requiring the same
review as code.

#### Scenario: The gate cannot be silenced by config

- **WHEN** someone attempts to reach a green gate by disabling a rule in
  `pyproject.toml`
- **THEN** that change is a config diff visible in review, and removing a
  per-site `# noqa` re-reveals the underlying violation

### Requirement: Lint is part of the shared gate

`uv run ruff check` SHALL be one of the commands in the documented local
gate (`mise run check`), the pre-commit hook, and the CI `test` step —
the same three commands with the same scopes everywhere (ruff first, as
the fastest fail-fast stage), so any consumer of the gate runs the
complete set. The test stage SHALL be `uv run pytest -q -n 4 --dist
loadfile` on every surface; the pytest and pyrefly stages MAY run
concurrently within a surface.

#### Scenario: Parity across consumers

- **WHEN** the hook script, `mise run check`, and the CI `test` step are
  compared
- **THEN** all three run `uv run ruff check`, `uv run pytest -q -n 4
  --dist loadfile`, and `uv run pyrefly check`, with ruff first on every
  surface

#### Scenario: Distribution flags are identical everywhere

- **WHEN** the pytest invocation in any gate surface is compared with any
  other
- **THEN** all carry `-n 4 --dist loadfile`, and none adds or removes
  scopes, filters, or severities

### Requirement: The lint check is fast and offline

`uv run ruff check` SHALL run entirely offline and complete in a small
fraction of a second on the whole tree, so it can lead every gate
invocation.

#### Scenario: Offline run

- **WHEN** `uv run ruff check` runs with no network access on a clean
  tree
- **THEN** it exits 0 without fetching anything, in well under a second
