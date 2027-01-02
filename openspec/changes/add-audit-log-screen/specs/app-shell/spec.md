# Spec Delta

## MODIFIED Requirements

### Requirement: Persistent navigation exposes every area

The UI SHALL present a persistent left navigation, visible on every screen,
linking the top-level areas (Orchestration → Jobs, Runs, Approvals, Data
sources → Freshness, Data sources → Lineage, Data sources → Catalog, Audit,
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

#### Scenario: Audit reachable from the nav on any screen

- **WHEN** a user selects Audit in the left navigation from any screen
- **THEN** the audit trail screen is displayed
- AND the breadcrumb names Audit
