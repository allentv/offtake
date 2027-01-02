# property-testing Specification Delta

## MODIFIED Requirements

### Requirement: The suite stays fast and offline

The full test suite (example-based and property-based) SHALL complete in
seconds with no network, no docker, and no dbt binary, with property
examples bounded by a registered fast profile. The gate SHALL run it
distributed (`-n 4 --dist loadfile`) while preserving that it exits 0 on
a clean tree and exits non-zero on any failure, with the same result as
a serial run over the same tree.

#### Scenario: Gate timing

- **WHEN** `uv run pytest -q -n 4 --dist loadfile` runs on the full suite
- **THEN** it completes in a few seconds and exits 0

#### Scenario: Distributed result matches serial result

- **WHEN** the same tree is run serially and distributed
- **THEN** both runs report the same pass/fail outcome, and per-file
  distribution keeps each module's tests together on one worker
