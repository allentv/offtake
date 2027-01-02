# Spec Delta

## MODIFIED Requirements

### Requirement: Commits run the shared quality gate

The repository SHALL provide a pre-commit hook, tracked in the repo, that
runs the documented local gate: `uv run ruff check` first, then `uv run
pytest -q -n 4 --dist loadfile` and `uv run pyrefly check` concurrently.
If any of those commands fails, the hook SHALL exit non-zero, surface that
command's failure output, and the commit SHALL be blocked. The hook's lint
and type-check stages SHALL run at full repository scope; the hook's
pytest stage SHALL run only tests related to the staged changes, with a
full-suite fallback on uncertainty, while `mise run check` and the CI
`test` step SHALL keep running the full suite.

#### Scenario: Clean tree commits proceed

- **WHEN** a commit is attempted while the gate is green
- **THEN** the hook exits 0 and the commit proceeds

#### Scenario: A type error blocks the commit

- **WHEN** the working tree contains a type error and a commit is attempted
- **THEN** the hook exits non-zero with pyrefly output naming the file and
  line, and no commit is created

#### Scenario: A lint violation blocks the commit

- **WHEN** the working tree contains a lint violation and a commit is
  attempted
- **THEN** the hook exits non-zero with ruff's output naming the file,
  line, and rule, and no commit is created

#### Scenario: A failing test blocks the commit

- **WHEN** the working tree contains a failing test related to the staged
  changes and a commit is attempted
- **THEN** the hook exits non-zero with the failing test's output and no
  commit is created

#### Scenario: Unrelated changes do not run the suite

- **WHEN** a commit stages only files that map to no tests (for example
  documentation)
- **THEN** the hook's pytest stage runs no tests while lint and type check
  still run at full scope, and the commit proceeds when they pass

#### Scenario: An uncertain mapping falls back to the full suite

- **WHEN** a commit stages a source file that maps to no test group, or a
  file that affects every test (a shared conftest or the pytest
  configuration)
- **THEN** the hook's pytest stage runs the full suite

#### Scenario: Hook matches the documented gate

- **WHEN** the hook's commands are compared with `mise run check` and the
  CI `test` step commands
- **THEN** all three surfaces run the same lint and type-check commands at
  full scope, the hook's pytest stage covers only tests related to the
  staged changes, and `mise run check` and CI run the full suite

#### Scenario: Concurrent stages still both report

- **WHEN** a commit is attempted with a type error while the test stage
  passes, pyrefly and pytest having started together
- **THEN** the hook exits non-zero with pyrefly's output and no commit is
  created
