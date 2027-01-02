# Proposal

## Why

Two production blockers are recorded against the same paragraph of
[docs/kubernetes.md](docs/kubernetes.md) ("Persistence and backup boundary"):

1. **Coordination flows still read a shared bind mount the k8s chart does not
   provide.** `docker-compose.yml` says so in as many words: *"A follow-up
   change migrates all three to the store and retires the mount."* Run
   snapshots already moved (`add-object-store-snapshots`); approvals, CI
   staging, and one artifact transport did not. In Kubernetes the approval
   record written by ui-api and the one read by the DAG's `await_approval`
   sensor are different files in different pods, so the gate never observes a
   decision. It fails *closed* (`airflow.py` creates a record and returns
   `False`), so prod apply hangs indefinitely rather than writing prod
   unapproved — safe, but the feature does not work.
2. **ui-api's operational stores are pod-local**, so they reset on
   reschedule: *"the ui-api role/device/credential/audit stores reset on
   reschedule until they move off local files."* That is silent loss of the
   append-only audit trail, every role assignment, every machine credential
   (which breaks CI authentication), and every device grant.

The stack is already configured for the fix: `OFFTAKE_ARTIFACTS_ROOT` is
`s3://offtake-artifacts` on every service in compose, and the Helm chart
*rejects* a non-`s3://` root (`config-guard.yaml`: "a filesystem root would
silently lose state on restart"). The store exists and is enforced — these
flows simply bypass it with hardcoded paths
(`snapshot.ARTIFACTS_MOUNT = /workspace/artifacts`, `OFFTAKE_ROLES_FILE`,
`OFFTAKE_CREDENTIALS_FILE`, `OFFTAKE_AUDIT_DB`).

## What Changes

- **No control-plane state may live only on pod-local storage.** Every piece
  of operational state — approval records, CI staging, role assignments,
  device grants, machine credentials, audit events — reads and writes through
  the configured store root (`$OFFTAKE_ARTIFACTS_ROOT`), which is a
  filesystem path or an `s3://` prefix, exactly as dbt artifacts already do.
- Approval records become observable by both the control-plane API and the
  scheduler's gate **without a shared volume**: same key, either backend.
- The ui-api identity stores (`roles`, device grants, credentials) move onto
  the same dual-backend document store. They hold JSON documents, which is
  precisely what `artifacts.write_event`/`read_event` already persist —
  atomic local replace or a single `put_object`.
- The audit trail keeps its semantics (append-only, JSON-schema-validated,
  hash-chained, age-retention sweep, queryable) on a backend that survives
  reschedule.
- `docker-compose.yml` retires the `./volumes/artifacts` coordination mount
  and the `docs/kubernetes.md` "Known k8s difference" paragraph is removed
  because the difference no longer exists.
- **No new dependencies**: boto3 is already in the approved list and already
  used by `artifacts.py`.

## Capabilities

### New Capabilities

- `control-plane-state` — where operational state lives and the guarantee
  that it survives a control-plane restart: a single configurable root with
  both filesystem and `s3://` backends, atomic document writes, cross-process
  visibility for coordination records, and restart-survival for identity and
  audit stores.

### Modified Capabilities

- `k8s-deployment` — "The deployment persists no state" currently enumerates
  only runs/snapshots/catalog; extend it to all control-plane operational
  state (approvals, roles, credentials, device grants, audit) so the chart's
  purpose line and its requirements agree with each other.
- `prod-apply` — the approval record must be observable by the API and the
  scheduler's gate through one store key, with no shared filesystem implied.
- `audit` — events SHALL survive a control-plane restart/reschedule; the
  existing chain, query, and retention guarantees are unchanged.
- `machine-identity` — one scenario says "the credential store **on disk**";
  the guarantee is about the store *at rest*, whichever backend serves it.

## Impact

- **Code**: `src/offtake/approvals.py` (5 `ARTIFACTS_MOUNT` sites),
  `src/offtake/orchestrators/airflow.py` (gate target), `src/offtake/worker.py`
  (CI mount root), `src/offtake/webapi/seams.py`, `src/offtake/rbac.py`,
  `src/offtake/devstate.py`, `src/offtake/credentials.py`,
  `src/offtake/audit.py`, and a small dual-backend document helper beside
  `artifacts.py`. `snapshot.find_run_snapshot` already accepts `s3://` roots —
  this change stops passing the local default where the root should be used.
- **Configuration**: `docker-compose.yml` (drop the coordination mount), chart
  values unchanged (`s3.artifactsRoot` is already required), env vars
  `OFFTAKE_ROLES_FILE`/`OFFTAKE_CREDENTIALS_FILE`/`OFFTAKE_AUDIT_DB` gain
  store-URI forms.
- **Migration**: existing local stores must be reachable after upgrade —
  seeded into the store root or read through during a compatibility window.
  This is the change's main operational risk and is planned in design.md.
- **Audit backend** is the one real design fork: append-only JSON objects in
  the store (keeps the chart zero-PVC and the audit chain walkable) versus
  keeping SQLite on a durable volume (simpler, but breaks the chart's
  no-PVC rule). Resolved in design.md.
- **Docs**: `docs/kubernetes.md` (remove the known-difference paragraph, keep
  the backup boundary), `docs/architecture.md` (where state lives), possibly
  `docs/authorization.md`/`docs/authentication.md` for store location.
- **Tests**: existing tests that point these stores at `tmp_path` via env vars
  keep working for the filesystem backend; new tests cover the `s3://` form
  and restart-survival (store content survives a re-instantiated process).
