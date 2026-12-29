# data-lineage Specification

## Purpose

Serve the project's lineage graph and a run's blast radius from persisted
dbt artifacts, and present them as an interactive screen where selecting a
node reveals everything downstream of it.

## Requirements

### Requirement: Lineage graph API serves a stripped graph from persisted artifacts

`GET /api/lineage` SHALL return the project's lineage as a compact
node/edge graph derived from a persisted `manifest.json` — newest run
snapshot first, falling back to the environment's stored manifest — with
each node carrying at least its unique id, resource type (model, test,
source, exposure), name, and project file path, and each edge derived
from the manifest's parent/child relations.

#### Scenario: Graph available after the first run

- **WHEN** at least one run snapshot containing a `manifest.json` exists
- **THEN** `GET /api/lineage` returns 200 with nodes for the project's
  models, tests, sources, and exposures and edges matching the manifest's
  parent/child relations

### Requirement: Lineage graph API reports an absent manifest as not found

When no manifest has been persisted yet, `GET /api/lineage` SHALL respond
with the standard 404 error envelope rather than an empty graph.

#### Scenario: No manifest yet

- **WHEN** `GET /api/lineage` is requested before any run has persisted a
  manifest
- **THEN** the endpoint responds with the standard error envelope
  (`{"error": {"code": "…", "message": "…"}}`) and a 404 status

### Requirement: Run-scoped blast radius comes from the run's persisted selection

`GET /api/runs/{run_id}/blast-radius` SHALL return, for a run that recorded
a state-based selection, the set of modified nodes and the set of nodes
downstream of them (the closure over the manifest's child relations),
sourced from the selection the build persisted — the API SHALL NOT
recompute state diffs itself. For a run with no persisted selection the
endpoint SHALL respond with the standard 404 error envelope.

#### Scenario: Blast radius for a state-based run

- **WHEN** a run built with state comparison persisted its selection
- **THEN** `GET /api/runs/{run_id}/blast-radius` returns 200 with the
  modified-node set and the downstream-closure set as unique ids

#### Scenario: Run without a selection

- **WHEN** the endpoint is requested for a run that executed a full build
  with no state comparison
- **THEN** the endpoint responds with the standard error envelope and a
  404 status

### Requirement: State-based builds persist their selection

A state-based build (a build with a state manifest available) SHALL record,
alongside the build's other target artifacts, the unique ids selected by
`state:modified` and by `state:modified+` as a `selection.json` file, so
downstream consumers read dbt's own state-diff result rather than
reimplementing it; run snapshots SHALL persist `selection.json` when it is
present. Builds without available state SHALL NOT record a selection file.

#### Scenario: State-based build records both sets

- **WHEN** `offtake ci build` runs with a prod manifest available and
  completes
- **THEN** a `selection.json` exists among the build's artifacts naming the
  modified nodes and the modified-plus-downstream nodes

#### Scenario: Full build records nothing

- **WHEN** `offtake ci build` runs with no state manifest and degrades to a
  full build
- **THEN** no `selection.json` is persisted for that run

### Requirement: Lineage screen renders the graph deep-linkable

The control-plane UI SHALL offer a Lineage screen, reachable from the left
navigation, that renders the graph from `GET /api/lineage` with a distinct
visual treatment per resource type (models, tests, sources, exposures), and
SHALL keep the screen's selected node in the URL so deep links and refresh
restore the same view.

#### Scenario: Open the lineage screen

- **WHEN** a user selects Lineage in the navigation while run snapshots
  exist
- **THEN** the graph renders with the project's models, tests, sources,
  and exposures visible

#### Scenario: Deep link restores the selection

- **WHEN** a URL naming a selected node is loaded or reloaded
- **THEN** the lineage screen renders with that node selected

### Requirement: Selecting a node highlights its downstream closure

On the lineage screen, selecting a node SHALL highlight the full set of
nodes downstream of it (everything the change could break), dim the rest of
the graph, and display counts of the highlighted set broken down by
resource type (e.g. N models, M tests). Selecting a node SHALL also offer
the run-scoped blast radius for runs that persisted a selection, showing
the modified nodes as the starting set.

#### Scenario: Downstream closure of a model

- **WHEN** a user selects a model that other models and tests depend on
- **THEN** those downstream models and tests are highlighted, everything
  else is dimmed
- AND a count of the highlighted nodes per resource type is displayed

#### Scenario: Leaf node has no downstream

- **WHEN** a user selects a node with no children in the graph
- **THEN** the highlight covers only that node and the count reflects it

### Requirement: Run results overlay the graph

When the lineage screen is viewed in the context of a run (or a blast
radius entry point from run detail), the nodes present in that run's
`run_results.json` SHALL carry their run outcome (at minimum Success,
Failure, Warning, Skipped) as a visual status on each node, using the same
outcome vocabulary as the run detail results table.

#### Scenario: Failed node is visible on the graph

- **WHEN** the lineage screen is opened in the context of a run in which a
  test failed
- **THEN** that test node displays the Failure outcome on the graph

### Requirement: The graph stays responsive at project scale

The lineage screen SHALL remain interactive with a graph of ~1,000 nodes:
rendering, selection, and closure highlighting must not block the browser
UI, with the typical blast-radius highlight (≤50 nodes) always fully
visible without manual panning at default zoom.

#### Scenario: Large project loads

- **WHEN** a user opens the lineage screen for a project with ~1,000
  graph nodes
- **THEN** the graph renders and node selection responds without a frozen
  or blank screen

#### Scenario: Typical blast radius fits the viewport

- **WHEN** a change highlights ~50 downstream nodes
- **THEN** the highlighted set is visible together at default view without
  manual panning