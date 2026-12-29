# dev-environment Specification

## Purpose

Make the developer toolchain reproducible on any fresh clone: tool
versions pinned in mise, packages pinned by uv, and one documented gate
command that local runs and CI share.

## Requirements

### Requirement: Tool versions are pinned declaratively

The repository SHALL declare its tool versions (Python, uv, Node) in a
tracked `mise.toml`, so `mise install` provisions a working toolchain
without global installs or tribal knowledge.

#### Scenario: Fresh clone provisioned by mise

- **WHEN** a new contributor runs `mise install` in a fresh clone
- **THEN** the pinned tool versions become available for the project

### Requirement: Packages stay uv-managed

Python package dependencies SHALL remain declared in `pyproject.toml` and
locked in `uv.lock`; mise SHALL NOT duplicate package management, and
adding a package SHALL touch only the uv files.

#### Scenario: Adding a dependency

- **WHEN** a new Python dependency is added
- **THEN** only `pyproject.toml` and `uv.lock` change

### Requirement: One gate command, shared by local and CI

A single documented check command SHALL run the complete gate (test suite
+ static type check); the CI pipeline SHALL invoke that same command, so
"works locally" and "green in CI" are the same statement.

#### Scenario: Running the full gate

- **WHEN** the documented gate command runs on a clean tree
- **THEN** the test suite passes and the type check reports zero errors,
  exiting 0

#### Scenario: CI mirrors local

- **WHEN** the CI pipeline's gate step is compared with the documented
  local command
- **THEN** they run the same checks over the same scopes
