# verification-reporting Specification

## Purpose

Publish machine-generated, reproducible evidence that the software
passes its quality gates — public CI status, coverage, security scan
results, and acceptance-run reports that any third party can
regenerate — so evaluators can judge the project's soundness without
trusting claims.

## Requirements

### Requirement: Every commit runs a publicly visible quality gate

The repository SHALL run the project's full quality gate — lint,
tests, and static type check — as a GitHub Actions check on every push
and pull request, with the result visible in the repository's public
checks UI. A change that fails the local gate SHALL fail the same
public check.

#### Scenario: Passing change shows a green public check

- **WHEN** a push passes lint, tests, and static type checking
- **THEN** the repository's checks UI reports a successful run for
  that commit

#### Scenario: Failing change fails the public check

- **WHEN** a push introduces a test, lint, or type-check failure
- **THEN** the public check reports failure for that commit

### Requirement: Test coverage is measured and published

The gate SHALL measure test coverage of the `offtake` package and
publish the resulting percentage in the CI run summary, retained as a
run artifact. Coverage SHALL be reported, not enforced: a coverage
change never alters the gate's pass/fail result.

#### Scenario: Coverage published on every run

- **WHEN** the public gate completes
- **THEN** the run summary states the coverage percentage for the
  `offtake` package
- AND the machine-readable coverage report is downloadable as an
  artifact of that run

### Requirement: Security scanning results and policy are published

The repository SHALL run OpenSSF Scorecard and CodeQL scanning with
results visible through the repository's GitHub security/insights UI,
and SHALL carry a `SECURITY.md` naming the supported version line and
a private vulnerability-reporting path.

#### Scenario: Scorecard results published

- **WHEN** the Scorecard workflow runs against the default branch
- **THEN** its results are visible from the repository page
- AND a Scorecard badge resolves for the repository

#### Scenario: CodeQL analyzes the codebase

- **WHEN** code is pushed to the default branch
- **THEN** CodeQL produces results for the repository's Python and
  JavaScript/TypeScript sources in the security UI

#### Scenario: Security policy present

- **WHEN** a reporter reads `SECURITY.md`
- **THEN** it states which version line is supported and how to
  report a vulnerability privately

### Requirement: Acceptance runs emit a shareable report

An acceptance script SHALL walk the MVP-SCOPE §8 demo steps against a
running stack and emit a markdown report recording each step's
PASS/FAIL/SKIP outcome with the git SHA and a UTC timestamp. Steps
that delete or mutate persisted state SHALL require explicit
confirmation and otherwise record SKIP, and any FAILED step SHALL make
the script exit non-zero.

#### Scenario: Successful run produces a complete report

- **WHEN** the acceptance script finishes with every step passing
- **THEN** the report lists each §8 step as PASS with the git SHA and
  UTC timestamp of the run
- AND the script exits 0

#### Scenario: Unconfirmed destructive step is skipped

- **WHEN** the script reaches a state-mutating step without explicit
  confirmation
- **THEN** that step records SKIP
- AND persisted state is left untouched

#### Scenario: Failing step fails the run

- **WHEN** any acceptance step fails
- **THEN** the report records that step as FAIL with its evidence
- AND the script exits non-zero

### Requirement: Verification procedures are documented

The docs site SHALL publish a verification page that names each
evidence source (pre-commit hook, CI gates, security scanners,
acceptance runs) and the exact commands to reproduce each report
locally, linked from the documentation navigation.

#### Scenario: Verification page builds with the docs site

- **WHEN** the documentation site is built by the docs gate
- **THEN** the verification page is present and reachable from the
  navigation
- AND each reported evidence source lists a local reproduction command
