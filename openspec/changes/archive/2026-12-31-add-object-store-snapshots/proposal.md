# Proposal

## Why

Run snapshots — the per-run copies of `manifest.json`, `run_results.json`,
`freshness.json`, `selection.json`, and step logs that back run detail,
lineage, and freshness — are the last control-plane state living on a
shared bind mount (`src/offtake/snapshot.py` hard-codes
`/workspace/artifacts`, and `webapi.py` deliberately keeps `s3://` roots
out of its read path). That mount forces the airflow, ui-api, and runner
containers onto one host (RWO), survives only as long as the docker
volume, and sits outside the artifact store's retention story — while the
D7 state it complements (`<root>/<project>/<env>/…`) already lives in
`s3://offtake-artifacts`. The k8s packaging (`add-k8s-deployment`) cannot
ship a volume-free chart until snapshots write to and read from the
configured store, and unified state under one prefix is what makes a
single lifecycle/retention policy possible.

## What Changes

- **Snapshot writes follow the store**: `snapshot_run` lands each run's
  snapshot under `<OFFTAKE_ARTIFACTS_ROOT>/runs/<dag_id>/<run_id>/` —
  an `s3://` prefix uploads, a filesystem root writes locally — instead
  of the fixed mount. The D7 keys (`<project>/<env>/…`) stay outside the
  `runs/` prefix, so state baselines are never caught by runs retention.
- **Control-plane reads follow the store**: run detail (results,
  artifacts, logs), lineage manifests, freshness snapshots, and catalog
  resolution read from the configured artifact store — S3 via boto3 when
  the root is `s3://`, filesystem otherwise — replacing the
  local-mount-only read path. ui-api gains the store env it lacks in
  compose (`OFFTAKE_ARTIFACTS_ROOT` + endpoint/creds).
- **Compose cutover (scoped, amended 2026-12-31)**: ui-api gains the store
  env (`OFFTAKE_ARTIFACTS_ROOT` + endpoint/creds) so all snapshot,
  lineage, freshness, and catalog reads serve from the store; the
  `volumes/artifacts` mounts stay on airflow and ui-api — approval
  records, CI staging/heartbeat, and the D7 artifact transport still
  ride them (all three landed after this change was authored) — and
  retire in a follow-up change. The runner keeps its documented
  bind-mount override.
- **Retention becomes one prefix**: snapshots live under a single
  `runs/` prefix in the store — an ops-level lifecycle rule (RustFS
  prefix rule, or AWS lifecycle) bounds run-detail history without
  touching D7 state. Documented, not automated.
- **Migration note**: pre-cutover snapshots on the host bind mount are
  not served afterward; docs give the one-line bulk upload for keeping
  them.
- Endpoint payloads and behavior are unchanged — this is a storage
  relocation, which is why the change declares `skip_specs: true`: the
  existing `run-monitoring`, `data-lineage`, `freshness-reporting`, and
  `data-catalog` requirements are storage-agnostic and keep holding.

### Capabilities

#### New Capabilities

- none.

#### Modified Capabilities

- none — see skip rationale above (`skip_specs: true`).

### Impact

- **Code**: `src/offtake/snapshot.py` (root-aware write + S3-aware
  finders), `src/offtake/webapi.py` (store-backed read paths, store
  error → standard envelope mapping), `docker-compose.yml` (ui-api env;
  mount retirement deferred to the follow-up change), docs
  (`architecture.md`, `ci.md`, `ui.md` where the bind mount is
  described, retention section).
- **Tests**: `tests/test_snapshot.py` and webapi tests extend the
  existing hermetic pattern (`monkeypatch.setattr(artifacts,
  "_s3_client", …)` — no network, no docker); `test_file_lengths.py`
  budget respected.
- **Contracts untouched**: D7 layout, endpoint routes/payloads, job spec
  `version: 1`, CLI exit codes. dbt's `--state` path is unaffected (it
  already reads the D7 prod key from the store).
- **Dependency**: `add-k8s-deployment` is blocked on this change
  applying first — **unblocked 2026-12-31**: all 5 tasks done, full gate
  green (`mise run check` exit 0, `docker compose config -q` clean), so
  the volume-free chart may now be implemented.
- **Observed pre-existing gap** [INFERENCE]: under the default compose
  stack ui-api has no store env and the read path excludes `s3://`, so
  store-persisted `catalog.json` appears unreachable from `GET
  /api/catalog` — this change closes that by construction; unit tests
  will pin the store-backed behavior.
