# Spec Delta

## ADDED Requirements

### Requirement: Run detail links to the run's blast radius

For a run that persisted a state-based selection, the run detail screen
SHALL offer a blast-radius entry point that opens the lineage screen
focused on that run's blast radius (modified nodes highlighted with their
downstream closure). Runs without a persisted selection SHALL NOT show the
entry point.

#### Scenario: State-based run offers the entry point

- **WHEN** a run detail screen opens for a run whose build recorded a
  state selection
- **THEN** the screen shows a blast-radius action
- AND activating it opens the lineage screen with that run's modified
  nodes and their downstream closure highlighted

#### Scenario: Full-build run shows no entry point

- **WHEN** a run detail screen opens for a run that executed a full build
  with no state selection
- **THEN** no blast-radius action is shown
