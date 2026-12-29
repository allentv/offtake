# Tasks

## 1. Root-aware snapshot writes

- [ ] 1.1 Make `snapshot_run` resolve `OFFTAKE_ARTIFACTS_ROOT` and land
  the snapshot under `<root>/runs/<dag_id>/<run_id>/` (s3 prefix →
  upload via the artifacts helpers; filesystem root → local tree as
  today), keeping missing-input tolerance and the returned destination;
  the DAG callable passes the env root (design D1). Tests: s3
  destination via the fake-client pattern, filesystem destination, logs
  tree included, absent inputs skipped. Verify:
  `uv run pytest tests/test_snapshot.py -q`

## 2. Store-backed control-plane reads

- [ ] 2.1 Convert the webapi read paths — run detail (results, artifact
  downloads, step logs), lineage manifest lookup, freshness snapshots,
  catalog resolution — to the configured store: boto3 list/get under
  `s3://`, filesystem logic otherwise; absent → existing 404 envelopes,
  connectivity → `store_unavailable` 5xx envelope (design D2/D3).
  Tests cover store-backed serving, fallback ordering (prod catalog →
  newest), 404-on-absent, and the connectivity envelope — all stubbed,
  no sockets. Verify: `uv run pytest tests/test_webapi_catalog.py
  tests/test_webapi*.py tests/test_snapshot.py -q`

## 3. Compose cutover

- [ ] 3.1 Add the store env to `ui-api` in `docker-compose.yml`
  (`OFFTAKE_ARTIFACTS_ROOT`, `AWS_ENDPOINT_URL`, creds — same values as
  airflow) and remove the `volumes/artifacts` mounts from `airflow` and
  `ui-api`; the runner keeps its bind-mount override and
  `volumes/warehouse` stays (design D4). Verify:
  `docker compose config -q` and grep confirms no service except the
  runner mounts `./volumes/artifacts`.

## 4. Docs

- [ ] 4.1 Update every doc describing the snapshots bind mount
  (`docs/architecture.md`, `docs/ci.md`, `docs/ui.md` as applicable):
  snapshot location now `<root>/runs/…`; add the retention section
  (scope lifecycle rules to `runs/`, never `<project>/<env>/`; example
  RustFS prefix rule and AWS lifecycle); add the historical-snapshot
  bulk-upload one-liner (design D5). Verify: documented paths/commands
  match the code and the compose file.

## 5. Integration check

- [ ] 5.1 Full gate green after the last change: `mise run check` plus
  `docker compose config -q`. Record in the change that
  `add-k8s-deployment` may now proceed.
