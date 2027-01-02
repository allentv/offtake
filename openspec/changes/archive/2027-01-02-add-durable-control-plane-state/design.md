# Design

## Context

`$OFFTAKE_ARTIFACTS_ROOT` is already the durable, dual-backend root the whole
stack is built around: compose sets it to `s3://offtake-artifacts` on every
service, and the Helm chart *refuses* a filesystem root
(`config-guard.yaml`: "a filesystem root would silently lose state on
restart"). `artifacts.py` already implements the two-backend discipline this
change needs — `is_s3_uri`, `write_event` (atomic local replace **or** a
single `put_object`), `read_event`, `get_object_text`, `list_objects` — and
`snapshot.find_run_snapshot` already answers with an `s3://` key prefix when
given one.

What is missing is that a handful of features never adopted it and instead
default to hardcoded local paths:

| State | Today | Consumers |
| --- | --- | --- |
| Approval records | `snapshot.ARTIFACTS_MOUNT` = `/workspace/artifacts` | ui-api (writes) + DAG `await_approval` gate (reads) |
| CI staging | `OFFTAKE_CI_MOUNT`, default `/workspace/artifacts` | worker + ui-api |
| Role assignments | `OFFTAKE_ROLES_FILE` → `.offtake/roles.json` | every authorized request |
| Device grants | `devstate` paths | device login + signed requests |
| Machine credentials | `OFFTAKE_CREDENTIALS_FILE` | bearer-token auth |
| Audit trail | `OFFTAKE_AUDIT_DB` → SQLite file | emit, query, verify, retention sweep |

Run snapshots *did* make this move (`add-object-store-snapshots`); these six
did not. That is the entire gap.

## Goals / Non-Goals

**Goals:**

- One store root serves dbt artifacts **and** operational state, on either
  backend, so a restarted control plane finds its own state.
- Two processes observing the same record need no shared volume.
- "Unreachable store" is never silently read as "empty store".
- Upgrading an existing stack keeps its roles, credentials, and audit trail.

**Non-Goals:**

- HA / multi-replica control plane. The system is a single control-plane
  process (approvals' decisions already assume this); this change makes state
  survive *restart*, not coordinate *concurrent* control planes.
- Moving rebuildable scratch (Airflow task logs, per-run CI workspaces,
  DuckDB warehouse files, dbt `target/`) — those are caches the spec permits.
- Changing any audit guarantee: schema, hash chain, query semantics, and
  retention behavior are untouched; only the backing store changes.
- Object-store lifecycle/retention policy configuration — the store owns
  retention, as `docs/architecture.md` already says.

## Decisions

### D1: Operational state keys derive from the single store root

Each store lives at `<root>/control-plane/<name>` — `roles.json`,
`devices.json`, `credentials.json`, `audit/<seq>-<id>.json` — while approval
records keep their existing `approvals/<run_id>.json` key so existing data
needs no rename. **Alternative:** a second root
(`OFFTAKE_STATE_ROOT`) — rejected: operators would provision, back up, and
gap-check two roots, and the chart already enforces exactly one `s3://`.

### D2: One document helper, dispatching on the scheme

A small helper beside `artifacts.py` (`get`/`put`/`delete`/`list`) reusing
`write_event`'s rule: filesystem → atomic temp-file + `os.replace`; `s3://` →
one `put_object`. Approvals, roles, device grants, and credentials become
JSON documents through it. **Alternative:** give each store its own backend
logic — rejected, that is precisely how this divergence happened.

### D3: The approval record is created when the run is created

Today the gate lazily creates a record on first poke, then reads it. Across
two processes that is a lost-update window: a poke reading "absent" can
overwrite a decision that lands before its write, leaving the run pending
forever (fail-closed, but stuck). Creating the record at run creation — for
every trigger path, API and scheduler alike — means the gate **only ever
reads**. The lazy create stays as a fallback for a record that is missing
(for example a run predating the migration), but never as the primary path.
**Alternative:** conditional write (`If-None-Match`) — rejected: correctness
would depend on backend support we cannot assume of every S3-compatible
store, and the ordering it protects against is removed instead.

### D4: Audit becomes one object per event, keeping its chain

The audit fork: **(a)** one JSON object per event in the store, **(b)** keep
SQLite on a PVC, **(c)** move to Postgres. Chosen: **(a)** — it reuses the
`write_event` pattern already used for CI events, keeps the chart's
zero-PVC rule intact (both (b) and the spec cannot be satisfied together),
and needs no new dependency ((c) would require adding a driver to the closed
approved list in AGENTS.md). The hash chain survives as data: each event
keeps its `seq` and previous hash, listing in key order walks the chain, and
`verify()` reads sequentially as it does now. Retention deletes objects older
than the window; query lists, filters, and paginates over the retained set.

**Trade-off accepted:** query becomes list-and-scan rather than SQL. Audit is
a low-volume, append-mostly, admin-facing trail, and the retention window
bounds the working set, so this is acceptable — and it is the price of
keeping both the zero-PVC rule and the no-new-dependency rule. If a trail
grows past what a scan should carry, that is the moment to revisit Postgres
with a deliberate dependency amendment.

### D5: Legacy env vars stay as overrides; boot migrates old data once

`OFFTAKE_ROLES_FILE`, `OFFTAKE_CREDENTIALS_FILE`, `OFFTAKE_AUDIT_DB`, and
`OFFTAKE_STATE_DIR` keep working as explicit location overrides (a path or
an `s3://` URI) — that is what existing tests and operators already set, and
it keeps the filesystem backend first-class. Absent an override, location
derives from the root (D1).

On startup, for each store, a key absent from the store but present at its
legacy local path is copied up — once, idempotently, and **never** overwriting
a key that already exists in the store. This makes an upgrade a restart
rather than a runbook step. **Alternative:** a manual `offtake` migration
command — rejected as the *only* path because an operator who misses it
quietly starts with no roles and no audit history.

### D6: Unreachable is not empty — reads fail closed

The helper raises the existing `ArtifactStoreError` on connectivity or
credential failure (it already never turns a miss into a silent `None` for
that class), and callers let it propagate: the app maps it to the existing
503 `store_unavailable` envelope, so an authorization check that cannot read
the role store denies instead of defaulting, and bearer validation that
cannot read the credential store rejects. Absence stays a clean miss so
existing 404/empty behaviors are unchanged.

**Considered and rejected:** an in-process TTL cache for role/credential
reads to avoid a store round trip per request. It buys latency we have not
measured and costs a revocation-staleness window; add it only if measurements
ask for it.

### D7: What is allowed to stay local

Only rebuildable scratch: Airflow task logs (snapshots already copy step
logs into the store at finalize), per-run CI workspaces, dbt `target/`, and
the DuckDB warehouse file when no Postgres warehouse is configured. Each is
listed as a cache in `docs/kubernetes.md`; none is a source of truth.

## Risks / Trade-offs

- [A race between two writers of one record after the in-process lock stops
  being sufficient] → D3 removes the only cross-process write ordering that
  mattered (approval create vs. decide); decisions remain single-writer.
- [Audit query cost grows with trail size] → retention bounds the object
  count; documented that production should set
  `OFFTAKE_AUDIT_RETENTION_DAYS`. Escalation path to Postgres recorded in D4.
- [Per-request store round trips add latency to authenticated calls] →
  measured before any cache is added (D6); MinIO-class GETs are single-digit
  ms on a LAN.
- [An operator upgrades without the boot migration ever finding local data
  (wrong volume, fresh install)] → migration only runs when the store key is
  absent, so it can never clobber store state; a missing store surfaces as
  503 rather than an empty authorization set.
- [Approvals semantics change subtly when the gate stops creating records] →
  the fallback create is retained for pre-migration runs, and the
  `prod-apply` gate scenarios pin observable behavior, not who created what.
- [The filesystem backend diverges from the object-store backend in some
  untested corner] → every store test runs against both backends where
  practical (the suite already parameterizes filesystem vs. `s3://` for
  artifacts).

## Migration Plan

1. Deploy the new build; boot-time bootstrap (D5) copies legacy local stores
   into the store root when their keys are absent.
2. `docker-compose.yml` drops the coordination mounts; the chart is unchanged
   (`s3.artifactsRoot` was already required). `docs/kubernetes.md` loses the
   "Known k8s difference" paragraph.
3. Verify: grant a role, issue a credential, approve a run, emit an audit
   event; restart the control plane; all four are still present, and the
   approved run's gate reads it as approved.
4. Rollback: revert the commit. Store keys written during the new version are
   inert under the old code, which reads its local paths again — provided the
   pre-upgrade volumes were not removed (they are not deleted by this change).

## Open Questions

None — the audit backend fork (the one decision that could have changed the
specs or the task breakdown) is resolved in D4 with its trade-off stated.
