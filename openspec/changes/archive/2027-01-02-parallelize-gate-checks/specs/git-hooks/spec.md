# git-hooks Specification Delta

## MODIFIED Requirements

### Requirement: Commits run the shared quality gate

The repository SHALL provide a pre-commit hook, tracked in the repo, that
runs the documented local gate: `uv run ruff check` first, then
`uv run pytest -q -n 4 --dist loadfile` and `uv run pyrefly check`
concurrently. If any of those commands fails, the hook SHALL exit
non-zero, surface that command's failure output, and the commit SHALL be
blocked. The hook's commands SHALL be the same commands, over the same
scopes, as `mise run check` and the CI `test` step.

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

- **WHEN** the working tree contains a failing test and a commit is
  attempted
- **THEN** the hook exits non-zero with the failing test's output and no
  commit is created

#### Scenario: Hook matches the documented gate

- **WHEN** the hook's commands are compared with `mise run check` and the
  CI `test` step commands
- **THEN** they are the same commands with the same scopes, regardless of
  whether stages run sequentially or concurrently on each surface

#### Scenario: Concurrent stages still both report

- **WHEN** a commit is attempted with a type error while the test stage
  passes, pyrefly and pytest having started together
- **THEN** the hook exits non-zero with pyrefly's output and no commit is
  created
