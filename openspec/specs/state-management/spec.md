# state-management Specification

## Purpose

Make dbt's state features work from day one: the artifact store's
per-environment `manifest.json` is the single state source that CI builds and
deferred jobs compare against, it can be bootstrapped from an externally
produced manifest, and consumers degrade gracefully while no state exists.

## Requirements

### Requirement: The artifact store manifest is the state source

Every non-apply state consumer (CI builds, deferred orchestrated jobs) SHALL
resolve its dbt `--state` from the project's environment manifest in the
artifact layout `<root>/<project>/<env>/` (default environment `prod`), for
both filesystem and `s3://` artifact roots.

#### Scenario: Manifest location follows the artifact layout

- **WHEN** a state consumer resolves the prod state for a project
- **THEN** it reads `manifest.json` under `<root>/<project>/prod/`
- AND the same key exists whether the artifacts root is a directory or an
  `s3://` prefix

### Requirement: State can be seeded from an external manifest

The system SHALL accept an externally produced dbt `manifest.json` (a local
run's `target/manifest.json` or an artifact downloaded from dbt Cloud) and
persist it as the chosen environment's manifest in the artifact store, so
state comparison becomes available without running a prod build first.

#### Scenario: Fresh stack seeds prod state

- **WHEN** an operator seeds a valid manifest file as the prod environment on
  a stack with no prior prod manifest
- **THEN** the manifest is persisted at `<root>/<project>/prod/manifest.json`
  AND the next CI build performs a state comparison against it

#### Scenario: Object-store root seeds too

- **WHEN** the artifacts root is an `s3://` prefix and a valid manifest is
  seeded
- **THEN** it is written to the project's prod prefix in the object store

### Requirement: Seeding validates the manifest

Seeding SHALL fail with exit code 2 and write nothing when the file is not a
dbt manifest (unparseable JSON, or a JSON value that is not an object
carrying `metadata.project_name`) or when the manifest's project name does
not match the target dbt project's name.

#### Scenario: Unparseable file rejected

- **WHEN** seeding is attempted with a file that is not valid JSON
- **THEN** the command exits 2 and no manifest is written

#### Scenario: Foreign project manifest rejected

- **WHEN** seeding is attempted with a manifest whose `metadata.project_name`
  differs from the target project's `dbt_project.yml` name
- **THEN** the command exits 2 naming both projects
- AND the environment's existing manifest, if any, is untouched

### Requirement: Seeding never silently replaces existing state

Seeding SHALL refuse to overwrite an existing environment manifest unless
explicitly forced, and SHALL report where the manifest was written on
success.

#### Scenario: Existing state protected

- **WHEN** seeding targets an environment that already has a manifest without
  a force flag
- **THEN** the command exits non-zero, leaving the existing manifest intact

#### Scenario: Forced replacement

- **WHEN** seeding targets an environment that already has a manifest with
  the force flag set
- **THEN** the existing manifest is replaced by the seeded one

### Requirement: Deferred jobs compare against prod state

An orchestrated job declared with `defer: true` SHALL run dbt with `--defer`
and `--state` pointing at the local prod manifest when one exists; when none
exists (including object-store roots with no local copy), the job SHALL run
without `--defer` and record a warning instead of failing.

#### Scenario: Deferred job with prod state present

- **WHEN** a job with `defer: true` runs while `<root>/<project>/prod/
  manifest.json` exists locally
- **THEN** its dbt command carries `--defer --state <prod manifest dir>`

#### Scenario: Deferred job degrades without state

- **WHEN** a job with `defer: true` runs with no local prod manifest
- **THEN** the job runs as a non-deferred dbt build
- AND a warning is recorded naming the job and the missing state

### Requirement: CI builds compare state when available

`offtake ci build` SHALL run dbt with `--defer --state <prod manifest>` when
the prod manifest exists, selecting `state:modified+` by default and any
explicit `--select` override otherwise; when the manifest is absent it SHALL
fall back to a full build with a warning, and object-store connectivity
failures SHALL be hard errors (exit 2).

#### Scenario: State comparison active

- **WHEN** CI builds while a prod manifest exists
- **THEN** dbt runs with `--defer --state` and `--select state:modified+`

#### Scenario: Explicit selection override

- **WHEN** CI builds with an explicit `--select` while a prod manifest exists
- **THEN** dbt runs with `--defer --state` using the given selection

#### Scenario: No state degrades to a full build

- **WHEN** CI builds with no prod manifest present
- **THEN** the build runs without state comparison
- AND a warning names the missing manifest location

#### Scenario: Store outage is a hard error

- **WHEN** CI builds against an `s3://` artifacts root that cannot be reached
- **THEN** the command exits 2 without running dbt
