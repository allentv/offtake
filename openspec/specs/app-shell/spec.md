# app-shell Specification

## Purpose

Give every control-plane screen dbt Cloud's navigational skeleton and shared
interaction conventions — persistent left nav, breadcrumb hierarchy, status
vocabulary, filter-chip tables, and explicit empty/error states — so an
analytics engineer can transfer muscle memory from dbt Cloud unchanged.

## Requirements

### Requirement: Persistent navigation exposes every area

The UI SHALL present a persistent left navigation, visible on every screen,
linking the top-level areas (Orchestration → Jobs, Runs, Approvals, Data
sources → Freshness, Data sources → Lineage, Data sources → Catalog,
Settings → Notification settings, Environment settings), and SHALL indicate
the current location with both a highlighted nav entry and a breadcrumb
following the area → list → detail hierarchy.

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

- **WHEN** a user selects Lineage under Data sources in the left navigation
  from any screen
- **THEN** the lineage screen is displayed
- AND the nav marks Data sources as the current area

#### Scenario: Catalog reachable from the nav on any screen

- **WHEN** a user selects Catalog under Data sources in the left navigation
  from any screen
- **THEN** the catalog screen is displayed
- AND the nav marks Data sources as the current area

#### Scenario: Approvals reachable from the nav on any screen

- **WHEN** a user selects Approvals under Orchestration in the left
  navigation from any screen
- **THEN** the Approvals screen is displayed
- AND the nav marks Orchestration as the current area

#### Scenario: Settings reachable from the nav on any screen

- **WHEN** a user selects Notification settings under Settings in the left
  navigation from any screen
- **THEN** the notification settings screen is displayed
- AND the nav marks Settings as the current area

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
- **THEN** the UI shows a Running status chip on that run's rows and detail
  header

#### Scenario: Undecided apply reads as Pending approval

- **WHEN** an apply run with an undecided approval request appears in
  run history
- **THEN** it carries a Pending approval status chip rather than Queued
  or Running

#### Scenario: Rejected apply reads as Cancelled

- **WHEN** a run whose apply request was rejected is displayed
- **THEN** it carries a Cancelled status chip

### Requirement: List screens are dense tables with filter chips

Every list screen (jobs, runs) SHALL present its data as a single dense
table with a filter-chip toolbar including at minimum a status filter;
applied filters SHALL appear as removable chips with a visible result count,
and filtering SHALL narrow the table without a full page navigation.

#### Scenario: Filter runs by status

- **WHEN** the user applies the Error filter on a runs list
- **THEN** only runs in the Error state remain visible
- AND the toolbar shows the active chip and the filtered count

#### Scenario: Clear filters restores the list

- **WHEN** the user removes all active filter chips
- **THEN** the full table is displayed again

### Requirement: Environment context is shown where it matters

Job rows, run rows, and job/run detail screens SHALL display the
environment name, and list screens SHALL offer an environment filter, so the
deployment context of every run is visible without opening it.

#### Scenario: Environment visible on a job row

- **WHEN** the Jobs list is displayed
- **THEN** each job row names the environment the job runs in

### Requirement: No screen fails silently

Every screen SHALL show an explicit empty-state message when its backing
data is empty, and a visible error notice with a retry affordance when the
data cannot be loaded — a screen SHALL never render blank or indefinitely
loading.

#### Scenario: Backend unreachable

- **WHEN** the control-plane API cannot be reached while opening the Jobs
  list
- **THEN** the screen displays an error notice with a retry control instead
  of empty content

#### Scenario: No runs yet

- **WHEN** a user opens run history before any run has occurred
- **THEN** an empty state explaining that no runs exist is shown
