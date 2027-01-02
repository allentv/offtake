# grafana-integration Specification

## Purpose

Make the control plane's metrics endpoint a first-class input to an
operator's Grafana: a compatibility contract on the metric names and labels
the shipped dashboards rely on, dashboards shipped as code with a
documented provisioning and scrape path, and panel marking aligned with the
alert-worthy classification.

## Requirements

### Requirement: Shipped dashboards consume a stability contract

The metric family names and label keys that shipped Grafana dashboards
query SHALL be treated as a compatibility contract on the metrics endpoint
defined by the `control-plane-observability` capability: renaming,
removing, or re-labeling any of them SHALL be treated as a breaking change
that updates every shipped dashboard in the same change. This change SHALL
NOT add, rename, or re-label any metric itself.

#### Scenario: Contract change updates dashboards atomically

- **WHEN** a change renames, removes, or re-labels a metric family or label
  key that a shipped dashboard queries
- **THEN** that same change updates the shipped dashboard JSON so no panel
  references the retired name

#### Scenario: Dashboards query only real metrics

- **WHEN** the metric names referenced in the shipped dashboard JSON are
  extracted and checked against the metric families served by the metrics
  endpoint
- **THEN** every referenced name resolves to an exposed family

### Requirement: Dashboards are shipped as versioned repo assets

The repository SHALL ship Grafana dashboard definitions as versioned files
under `deploy/grafana/`, importable into a Grafana instance through
documented provisioning without editing the JSON by hand.

#### Scenario: Dashboard files are machine-readable

- **WHEN** the dashboard files under `deploy/grafana/` are parsed
- **THEN** each parses as a valid Grafana dashboard JSON document with a
  unique dashboard UID

#### Scenario: Documented provisioning imports the dashboards

- **WHEN** an operator follows the documented provisioning steps against a
  Grafana instance
- **THEN** the shipped dashboards appear without manual JSON edits

### Requirement: Scrape and datasource setup is documented

Documentation SHALL provide a complete Prometheus scrape configuration for
the metrics endpoint — job name, admin bearer-token authentication, and
scrape interval — plus the Grafana datasource wiring the shipped dashboards
consume, so panels populate from a running stack. It SHALL also state that
routing an alert-worthy signal through Alertmanager or Grafana-side
alerting **replaces** — never complements — the built-in control-plane
delivery for that signal.

#### Scenario: Routing guidance prevents double-notify

- **WHEN** an operator follows the documented alert-routing guidance for a
  signal that built-in control-plane delivery already notifies on
- **THEN** the guidance directs them to disable built-in delivery for that
  signal rather than run both paths

#### Scenario: Documented scrape feeds the dashboards

- **WHEN** an operator applies the documented scrape job and datasource
  configuration against a running stack with valid credentials
- **THEN** the shipped dashboards display live series for the metric
  families they query

### Requirement: Panels map to the alert-worthy classification

Dashboard panels rendering metric families classified alert-worthy by the
`control-plane-observability` capability SHALL carry an alert-oriented
marking (threshold or annotation) consistent with that classification, and
panels rendering informational families SHALL NOT carry it.

#### Scenario: Alert-worthy panels marked

- **WHEN** an operator opens the shipped dashboards
- **THEN** every panel backed by an alert-worthy metric family carries the
  alert marking

#### Scenario: Informational panels unmarked

- **WHEN** an operator opens the shipped dashboards
- **THEN** panels for request counts, develop in-flight usage, and login
  throttle trips carry no alert marking

### Requirement: Shipped dashboards cover the full metric set

The shipped dashboards SHALL visualize every metric family the metrics
endpoint exposes, so an operator needs no hand-built panel to see a signal
the control plane publishes.

#### Scenario: Every exposed family has a panel

- **WHEN** the metric families served by the metrics endpoint are compared
  with the queries in the shipped dashboards
- **THEN** each exposed family is queried by at least one panel
