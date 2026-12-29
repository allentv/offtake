# static-type-checking Specification

## Purpose

Make static types a merge gate: pyrefly reports zero errors over the
project's Python on every local check and in CI, with suppressions that
stay visible and narrow.

## Requirements

### Requirement: Type checking reports zero errors

The project SHALL type-check with pyrefly over `src/offtake`, `tests`, and
`dags/`, and the check SHALL exit non-zero whenever any type error is
present. A clean tree exits 0.

#### Scenario: A type error fails the gate

- **WHEN** a change introduces a type error (e.g. calling `.split()` on a
  value the signature types as optional without narrowing it)
- **THEN** `pyrefly check` exits non-zero and names the file, line, and
  violated rule

#### Scenario: Clean tree passes

- **WHEN** the working tree contains no type errors
- **THEN** `pyrefly check` exits 0

### Requirement: Suppressions are explicit and per-site

Type errors SHALL be suppressible only by an inline `pyrefly: ignore`
comment on the exact line that triggers them; the configuration SHALL NOT
lower error severities or exclude files to reach a green gate. Today's
sanctioned use is imports of packages deliberately absent from the dev
environment (the `airflow` package, which only exists inside containers).

#### Scenario: Removing a suppression reveals the error

- **WHEN** the `pyrefly: ignore[missing-import]` comment is removed from
  an `airflow` import
- **THEN** `pyrefly check` reports a missing-import error at that line

#### Scenario: The gate cannot be silenced by config

- **WHEN** someone attempts to reach a green gate by downgrading severities
  in `pyproject.toml` or excluding checked paths
- **THEN** that change is a config diff requiring the same review as code
  (suppressions and scope are declared in the tracked config file)

### Requirement: The gate needs no network and runs in seconds

`pyrefly check` SHALL run entirely offline against the project venv and
complete fast enough to run on every save/check cycle (observed: ~1s on
the current tree).

#### Scenario: Offline run

- **WHEN** `pyrefly check` runs with no network access
- **THEN** it exits 0 on a clean tree without fetching anything

### Requirement: Local and CI run the same check

CI SHALL run the identical pyrefly command documented for local use, so a
locally-green tree is CI-green and vice versa.

#### Scenario: Parity

- **WHEN** the documented local gate command and the CI step command are
  compared
- **THEN** they are the same command with the same scope
