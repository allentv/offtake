# property-testing Specification

## Purpose

Pin invariants of the pure cores with property-based tests — whole input
spaces, not hand-picked examples — while keeping the suite seconds-fast
and failures reproducible.

## Requirements

### Requirement: Job-spec parsing invariants are property-tested

Generated-input properties SHALL pin: parsing is deterministic for
identical input, fields survive unparsed without coercion, non-boolean
`freshness`/`docs_refresh` are always rejected, 4-field schedules are
always rejected, and duplicate job names are always reported.

#### Scenario: A coercing parser fails the property

- **WHEN** parsing is changed to coerce truthy values into the boolean
  fields (e.g. accepting `"freshness: yes"` by casting)
- **THEN** the non-boolean-rejection property fails with a minimal
  counterexample

### Requirement: DAG render invariants are property-tested

Generated-input properties SHALL pin: the task set follows the job's flags
exactly, the `docs_refresh` task is chained with `all_success`, the build
command carries the job's declared dbt arguments in order with no
unexpected flags, schedule/start-date/catchup pass through unchanged, and
every task has a failure callback attached.

#### Scenario: A flag-dropping render fails the property

- **WHEN** the render layer drops a declared job argument (e.g. omits
  `--full-refresh` from the build command)
- **THEN** the build-command property fails and names the counterexample

### Requirement: Profiles rendering invariants are property-tested

Generated-input properties SHALL pin: an unknown target is rejected with
an error, and a rendered profile round-trips losslessly through YAML.

#### Scenario: A silently-defaulting profile fails the property

- **WHEN** `build_profile` is changed to fall back to a default target
  instead of raising for an unknown one
- **THEN** the target-membership property fails with a minimal
  counterexample

### Requirement: Property failures are reproducible

A failing property SHALL print a minimal counterexample, and re-running the
suite SHALL reproduce the same failure (hypothesis's recorded examples are
re-run on subsequent runs).

#### Scenario: Counterexample survives a rerun

- **WHEN** a property fails once
- **THEN** re-running the suite fails again on the same (shrunk)
  counterexample until the defect is fixed

### Requirement: The suite stays fast and offline

The full test suite (example-based and property-based) SHALL complete in
seconds with no network, no docker, and no dbt binary, with property
examples bounded by a registered fast profile.

#### Scenario: Gate timing

- **WHEN** `uv run pytest -q` runs on the full suite
- **THEN** it completes in a few seconds and exits 0

### Requirement: Properties add no runtime dependencies

Hypothesis SHALL live in the dev dependency group only; installed
production environments SHALL NOT gain any package because of this
capability.

#### Scenario: Runtime dependency set unchanged

- **WHEN** the project is installed without the dev group
- **THEN** hypothesis is not present in the environment
