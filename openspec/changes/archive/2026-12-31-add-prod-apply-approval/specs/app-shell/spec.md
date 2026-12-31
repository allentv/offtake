# Spec Delta

## MODIFIED Requirements

### Requirement: Run states use dbt Cloud's status vocabulary

The UI SHALL label run states with dbt Cloud's names — Queued, Starting,
Running, Success, Error, Cancelled — mapping the orchestrator's reported
states onto them (queued → Queued, running → Running, success → Success,
failed → Error), plus Pending approval for an apply run whose approval
request is undecided and Cancelled for a rejected one, and SHALL render
each state as a visually distinct status chip that is used consistently
on every screen a state appears.

#### Scenario: Failed run reads as Error

- **WHEN** a run whose dbt build failed is displayed anywhere in the UI
- **THEN** it carries an Error status chip, not "failed"

#### Scenario: In-flight run reads as Running

- **WHEN** the orchestrator reports a run as in progress
- **THEN** the UI shows a Running status chip on that run's rows and
  detail header

#### Scenario: Undecided apply reads as Pending approval

- **WHEN** an apply run with an undecided approval request appears in
  run history
- **THEN** it carries a Pending approval status chip rather than Queued
  or Running

#### Scenario: Rejected apply reads as Cancelled

- **WHEN** a run whose apply request was rejected is displayed
- **THEN** it carries a Cancelled status chip

### Requirement: Persistent navigation exposes every area

The UI SHALL present a persistent left navigation, visible on every screen,
linking the top-level areas (Orchestration → Jobs, Orchestration → Runs,
Orchestration → Approvals, Data sources → Freshness, Data sources →
Lineage, Data sources → Catalog, Settings → Notification settings,
Environment settings), and SHALL indicate the current location
with both a highlighted nav entry and a breadcrumb following the
area → list → detail hierarchy.

#### Scenario: Navigate between areas from any screen

- **WHEN** a user is on the run detail screen and selects "Jobs" in the left
  navigation
- **THEN** the Jobs list is displayed
- AND the nav marks Orchestration as the current area

#### Scenario: Deep link and refresh preserve the screen

- **WHEN** a browser URL pointing directly at a run detail page is loaded or
  reloaded
- **THEN** the same run detail screen renders with the navigation intact

#### Scenario: Lineage reachable from the nav on any screen

- **WHEN** a user selects Lineage under Data sources in the left
  navigation from any screen
- **THEN** the lineage screen is displayed
- AND the nav marks Data sources as the current area

#### Scenario: Catalog reachable from the nav on any screen

- **WHEN** a user selects Catalog under Data sources in the left
  navigation from any screen
- **THEN** the catalog screen is displayed
- AND the nav marks Data sources as the current area

#### Scenario: Approvals reachable from the nav on any screen

- **WHEN** a user selects Approvals under Orchestration in the left
  navigation from any screen
- **THEN** the Approvals screen is displayed
- AND the nav marks Orchestration as the current area

#### Scenario: Settings reachable from the nav on any screen

- **WHEN** a user selects Settings under Settings in the left navigation
  from any screen
- **THEN** the settings screen is displayed
- AND the nav marks Settings as the current area
