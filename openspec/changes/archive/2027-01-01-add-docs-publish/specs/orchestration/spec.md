# Spec Delta

## MODIFIED Requirements

### Requirement: Successful runs can refresh the docs site

The system SHALL regenerate the documentation site after a run of a job whose
spec opts in (`docs_refresh`) and SHALL publish the regenerated site to the
location the stack serves at `/docs/`, and SHALL NOT regenerate or publish it
when that run fails.

#### Scenario: Docs refresh after opted-in success

- **WHEN** a run of a job with `docs_refresh` enabled completes successfully
- **THEN** the docs site is regenerated from the project's current state
- AND the site served at `/docs/` reflects the regenerated content

#### Scenario: Fresh stack first opted-in run

- **WHEN** a fresh stack whose docs directory has never been populated
  completes its first successful run of a job with `docs_refresh` enabled
- **THEN** `/docs/` serves the project's models, lineage graph, and test
  results without any manual copy step beyond the documented bootstrap

#### Scenario: No refresh on failure

- **WHEN** a run of a job with `docs_refresh` enabled fails
- **THEN** the docs site is not regenerated
- AND the previously served site remains unchanged
