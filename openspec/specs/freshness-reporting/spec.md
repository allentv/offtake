# freshness-reporting Specification

## Purpose

Surface `dbt freshness` results in the control plane as a per-source table
with thresholds and Pass/Warn/Error status — dbt Cloud's freshness report —
so staleness is visible without reading artifacts by hand.

## Requirements

### Requirement: Freshness results are shown per source

The freshness screen SHALL list, for every source in the latest freshness
results: source name, last loaded timestamp (`max_loaded_at`), current age,
the configured warn and error thresholds, and a Pass/Warn/Error status
chip.

#### Scenario: Results within thresholds

- **WHEN** a freshness run completed with all sources inside their
  thresholds
- **THEN** every row shows a Pass chip
- AND the ages displayed correspond to the recorded results

#### Scenario: Warn and Error rows distinguished

- **WHEN** the latest results contain one source past its warn threshold and
  one past its error threshold
- **THEN** those rows show Warn and Error chips respectively
  with their threshold values visible

### Requirement: Results are attributed to a point in time

The screen SHALL display when the shown freshness results were produced
(the results snapshot time), so users can tell current staleness data from
old data.

#### Scenario: Stale results are identifiable

- **WHEN** the displayed results come from the last nightly run
- **THEN** the screen shows that run's snapshot timestamp alongside the
  table

### Requirement: Absent results produce guidance, not a blank table

When no freshness results exist yet (fresh checkout, or no opted-in job has
run), the screen SHALL show an empty state explaining that freshness runs
as part of jobs that opt into it — never an empty table without context.

#### Scenario: Fresh checkout

- **WHEN** the freshness screen is opened before any opted-in job has
  completed
- **THEN** an empty state explains how freshness results are produced

### Requirement: Displayed statuses agree with run outcomes

The statuses on the freshness screen SHALL be consistent with the recorded
run outcomes of the freshness check: an Error-level breach corresponds to a
failed run, a Warn-level breach to a successful run.

#### Scenario: Error breach matches run history

- **WHEN** a freshness check reports a source past its error threshold
- **THEN** the freshness screen shows an Error chip for that source
- AND the corresponding run in run history is recorded as Error

#### Scenario: Warn breach does not fail the run

- **WHEN** a freshness check reports a source past warn but within error
  threshold
- **THEN** the freshness screen shows a Warn chip
- AND the corresponding run in run history is recorded as Success
