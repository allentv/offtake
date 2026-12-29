# data-catalog Specification

## Purpose

Give users the self-hosted counterpart of dbt Cloud's Catalog: every dbt
build produces dbt's warehouse-metadata artifact (`catalog.json`), it
persists per environment in the artifact store, and the control-plane
serves and presents it as a browsable screen of relations and their real
warehouse column types.

## Requirements

### Requirement: Builds produce the catalog artifact

Every dbt build path — CI builds and orchestrated job runs alike — SHALL
produce dbt's `catalog.json` for the project's warehouse relations as part
of the build itself, independent of the `docs_refresh` opt-in.

#### Scenario: Successful build yields a catalog

- **WHEN** a CI build or an orchestrated job run completes
- **THEN** `target/catalog.json` describes the project's built relations
  with their columns and warehouse data types

#### Scenario: Docs opt-in does not gate the catalog

- **WHEN** a job whose spec does not enable `docs_refresh` runs a build
- **THEN** the build still produces `target/catalog.json`

#### Scenario: Failed build still refreshes the catalog

- **WHEN** a build fails while the warehouse remains reachable
- **THEN** `target/catalog.json` is still written, reflecting the
  relations that exist in the warehouse

### Requirement: The catalog persists per environment

The artifact store SHALL persist `catalog.json` under
`<root>/<project>/<env>/` alongside `manifest.json` and `run_results.json`
for both filesystem and object-store roots — on prod artifact publishes
and on dev-identified builds — and a run that produced no catalog SHALL
still persist its remaining artifacts unchanged.

#### Scenario: Prod publish carries the catalog

- **WHEN** an apply run publishes its artifacts to the prod environment
- **THEN** `<root>/<project>/prod/catalog.json` is present in the artifact
  store

#### Scenario: Dev build keeps its own catalog

- **WHEN** a dev-identified build completes with a catalog produced
- **THEN** the catalog persists under `<root>/<project>/dev-<user>/`

#### Scenario: Artifacts from before the change still persist

- **WHEN** a build produced no `catalog.json` (for example, a run whose
  artifacts predate this capability)
- **THEN** artifact persistence succeeds and stores the manifest and
  run-results files as before

### Requirement: Catalog API serves the persisted catalog

The control-plane API SHALL serve `GET /api/catalog` returning the prod
environment's persisted catalog when one exists, falling back to the most
recently persisted catalog of any other environment — each relation's
metadata and its columns with warehouse data types — and SHALL report an
absent or unreadable catalog with the standard not-found error envelope.

#### Scenario: Catalog available after a prod publish

- **WHEN** the prod environment has a persisted catalog and the endpoint
  is requested
- **THEN** the response lists the prod cataloged relations with their
  columns and warehouse data types

#### Scenario: Fresh stack falls back to the newest catalog

- **WHEN** no prod catalog exists but a dev-identified build persisted one
- **THEN** the endpoint returns that catalog instead of not found

#### Scenario: No catalog yet

- **WHEN** the endpoint is requested before any build persisted a catalog
- **THEN** the API responds with the standard 404 error envelope used by
  the other not-found endpoints

#### Scenario: Unreadable catalog is not an error response

- **WHEN** the persisted catalog file exists but cannot be parsed as a
  JSON object
- **THEN** the API responds with the standard 404 error envelope instead
  of a 500-class failure

### Requirement: Catalog screen browses relations and columns

The control-plane UI SHALL provide a Catalog screen, reachable from the
left navigation and deep-linkable, listing the project's cataloged
relations with name, schema, and type, and opening a per-relation detail
that shows its columns — name, warehouse data type, comment, and ordinal.
Before any catalog exists the screen SHALL show an explicit empty state
per the app-shell empty-state convention.

#### Scenario: Browse to a relation's columns

- **WHEN** a user opens the Catalog screen and selects a relation
- **THEN** the detail view lists that relation's columns with their
  warehouse data types

#### Scenario: Deep link opens a relation directly

- **WHEN** a browser URL pointing at a specific relation's catalog detail
  is loaded or reloaded
- **THEN** that relation's detail renders with the navigation intact

#### Scenario: No catalog yet

- **WHEN** a user opens the Catalog screen before any build persisted a
  catalog
- **THEN** an empty state explains that running a build produces the
  catalog, instead of a blank or indefinitely loading screen
