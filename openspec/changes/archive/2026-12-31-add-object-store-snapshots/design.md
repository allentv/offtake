# Design

## Context

`snapshot_run` (written from the DAG's finalization task,
`orchestrators/airflow.py:_snapshot_callable`) copies artifacts and step
logs into `<mount>/runs/<dag_id>/<run_id>/` with `mount` defaulting to
`/workspace/artifacts`; its module docstring states the destination is
*"independent of `$OFFTAKE_ARTIFACTS_ROOT`, which the airflow service
points at the S3 store."* `webapi.py` serves run detail, lineage,
freshness, and catalog exclusively from local paths — `_find_catalog`
documents *"an `s3://` root stays out of the read path (no network)."*
In compose, airflow/runner run with `OFFTAKE_ARTIFACTS_ROOT=
s3://offtake-artifacts` while ui-api gets **no** store env at all, and
airflow + ui-api + runner all mount `./volumes/artifacts`. Tests are
hermetic: `tests/test_artifacts.py` stubs the client via
`monkeypatch.setattr(artifacts, "_s3_client", …)`; `tests/test_snapshot.py`
exercises plain file copying with explicit `mount` arguments.

## Goals / Non-Goals

**Goals:**

- One store, one prefix scheme: all control-plane state reachable from
  `OFFTAKE_ARTIFACTS_ROOT` alone; zero shared volumes required.
- Identical endpoint behavior (routes, payloads, envelopes) in compose;
  hermetic tests throughout.
- Enable the volume-free chart (`add-k8s-deployment`).

**Non-Goals:**

- Automating retention (a lifecycle rule is ops config; we document it).
- Changing the D7 layout, endpoint routes, or dbt `--state` paths
  (already store-backed).
- Retrofitting historical snapshots into the store (documented one-line
  bulk upload instead).
- Swapping the S3 server image (RustFS vs rusts3 vs Garage — separate
  concern; the chart parameterizes it anyway).

## Decisions

**D1 — Snapshot destination is root-relative, resolved exactly like
D7**: `snapshot_run` resolves `OFFTAKE_ARTIFACTS_ROOT` and writes to
`<root>/runs/<dag_id>/<run_id>/` — `s3://` prefixes upload (boto3,
reusing the artifacts helpers), filesystem roots write directories as
today. The `runs/` segment sits beside, never inside, `<project>/<env>/`
— retention scoped to `runs/` can never expire a state baseline.

**D2 — ui-api resolves the store once per read**: root is `s3://` →
list/get via boto3 (`ListObjectsV2` under `runs/…`, `…/*/…/catalog.json`);
otherwise the current filesystem logic minus the mount special-case.
Absent objects → existing 404 envelopes (spec-mandated for catalog);
store connectivity failures → a `store_unavailable` error envelope with
5xx status (new mapping, same envelope shape — network is now part of
this process, unlike the old "no network" read path).

**D3 — Logs ship as objects**: the `logs/` tree becomes objects under
the run prefix; the step-log endpoint fetches the requested files rather
than reading a directory. Payloads unchanged; per-file `GetObject` is
acceptable at MVP scale (no streaming redesign).

**D4 — Compose cutover (scoped; amended 2026-12-31)**: ui-api gains
`OFFTAKE_ARTIFACTS_ROOT` + `AWS_ENDPOINT_URL` + creds (same values
airflow uses). The `./volumes/artifacts` mounts on airflow and ui-api
are **kept**: D4 was authored 2026-12-29, before `add-prod-apply-approval`
and `add-ci-runner-topology` (archived 2026-12-31) landed three
coordination flows that ride the shared mount — approval records
(`approvals/`, written by ui-api, read by the DAG's `await_approval`
sensor), CI staging (`runs/ci/<id>/` + heartbeat `_ci/worker.json`), and
the D7 artifact transport (`POST/GET /api/artifacts/…`). Removing the
mounts now would break all three; **mount retirement moves to a
follow-up change** that migrates them to the store. The runner keeps its
mount because the documented filesystem-override mode depends on it.
`volumes/warehouse` (DuckDB) is untouched — warehouse stays compose-scoped
per product direction.

**D5 — No read shim for historical snapshots**: post-cutover, old
bind-mount snapshots are simply not served. Docs carry the migration
command (`aws s3 cp volumes/artifacts/runs <root>/runs --recursive`).
A permanent dual-read path would keep the mount dependency alive — the
opposite of this change — so it is a documented cutover, not a fallback.

**D6 — Errors and tests stay hermetic**: all S3 reads/writes go through
functions that tests stub with the existing fake-client pattern; no test
opens a socket. Snapshot tests gain s3-destination cases alongside the
filesystem ones; webapi tests cover store-backed serving, 404-on-absent,
and the connectivity envelope.

## Risks / Trade-offs

- [Reads now require network in prod] → same dependency the write path
  already had; envelope mapping covers outage modes; unit-tested.
- [Log-tree fetch cost (N objects per run detail)] → bounded by
  retention and MVP scale; acceptable.
- [Pre-existing catalog reachability gap [INFERENCE]] → store-backed
  reads close it by construction; task 2 verifies the behavior in tests.
- [ui-api/store credentials now mandatory in compose] → reuses the exact
  env block airflow already has; misconfiguration surfaces as the new
  `store_unavailable` envelope, not a crash.

## Migration Plan

Deploy order: ship change → new runs snapshot to the store (old ones
stay on the host volume, unserved) → optionally bulk-upload history per
docs → the ui-api store env ships with this release's compose file;
mount retirement lands with the follow-up that migrates the three
coordination flows. Rollback = revert; host volume was never deleted.

## Open Questions

None.
