# Design

## Context

`docs/kubernetes.md` §"Persistence and backup boundary" (line 263) already
draws the line correctly — three durable dependencies (object store,
Airflow metadata database, warehouse) versus the pod-local scratch table —
but stops at *"Those three services are yours to back up"* (line 267) with
no procedure and no check. The product already owns everything needed to
make the store half executable: `artifacts.py` gives the dual-backend walk
(`artifacts_root`, `is_s3_uri`, `s3_split`, `list_objects`,
`read_event`, line numbers in proposal.md), `audit.verify()` gives a
chain walk with the project's exit convention, and `cli_core.py:18-20`
pins `EXIT_OK`/`EXIT_DBT_FAIL`/`EXIT_CONFIG`. See proposal.md for
motivation; specs/backup-recovery/spec.md for the contract this design
implements.

Two constraints shape the approach:

1. **`add-durable-control-plane-state` has landed** (archived
   2027-01-02). One root (`$OFFTAKE_ARTIFACTS_ROOT`, filesystem or
   `s3://`) holds *all* control-plane operational state under
   `control-plane/` and `approvals/` (its D1), and unreachable ≠ empty
   (its D6). Audit is one object per event carrying `seq` and
   `prev_hash` — keyed by position as refined by
   `add-ha-control-plane` D4: zero-padded `<seq>.json` plus the
   `head.json` high-water mark, with the predecessor `<seq>-<uuid>.json`
   layout still readable. This change backs up that root; it never moves
   state or touches the zero-PVC chart rule.
2. **No new dependencies.** `pyproject.toml` carries no Postgres driver, so
   the product cannot and will not dump the metadata database or warehouse
   itself — those halves of the runbook use the operator's own tooling.

## Goals / Non-Goals

**Goals:**

- A backup of the store root is a faithful, self-describing copy (manifest
  is the completion marker), restorable onto either backend.
- Verification distinguishes *complete* (every manifest key, checksum
  equal) from *consistent* (the audit chain walks) and proves both.
- The rehearsal cycle — backup → destroy → restore → verify → re-observe —
  runs in CI on both backends, so "recovery works" is a test result, not a
  claim.
- Every durable dependency's runbook procedure ends in a named check.

**Non-Goals:**

- Incremental, deduplicating, or scheduled backups — cadence and retention
  are the operator's (cron, bucket versioning); `runs/` lifecycle stays a
  store-side rule (`docs/architecture.md:236-250`).
- Product-side dump/restore of the Airflow metadata database or warehouse —
  no driver exists and the chart never sees those connection secrets'
  credentials in a form we should use for bulk export; the runbook names
  `pg_dump`/`pg_restore`-class commands instead.
- Backing up rebuildable scratch (the `docs/kubernetes.md` table).
- HA, cross-region replication, or point-in-time object-store recovery.

## Decisions

### D1: One command group, store root only; DBs stay operator tooling

`offtake backup create|restore|verify` operates solely on the configured
store root, reusing the `artifacts.py` helpers for both backends. The
Airflow metadata database and warehouse get runbook procedures (operator's
DB tooling) with their own verification steps, not product commands.
**Alternative:** a `backup db` subcommand driving `pg_dump` over the
configured connection — rejected: adds subprocess coupling to operator
databases the product otherwise only talks to through dbt/Airflow, needs
credentials the chart deliberately keeps out of the control plane, and
`pyproject.toml` has no Postgres driver to build a verify half with.

### D2: Backup format = payload copy + `manifest.json`, manifest written last

`create` walks the root (paginated `list_objects`), copies each key whole
to `<destination>/…`, and writes `<destination>/manifest.json` **after**
the walk completes: per-key sha256 + size, key count, source root, capture
timestamp. The manifest's presence *is* the completion marker — an
interrupted walk leaves payload without a manifest, which `restore` and
`verify` both refuse (exit 2). Objects are read whole (the same
whole-object reads `write_event`/`read_event` guarantee today), so no key
is ever captured torn. **Alternative:** a single tar archive — rejected:
verify needs random access by key anyway, and tar forces full
materialization of multi-GB stores for a filesystem→`s3://` restore.

### D3: Restore mirrors seeding's protection; force is explicit

`restore` loads the manifest first; any target key already present aborts
with exit 2 and nothing written unless `--force`. Missing/unreadable
manifest likewise exits 2 with nothing written. This is exactly the
"Seeding never silently replaces existing state" contract from
`state-management`, reused rather than invented.

### D4: Verify takes a target; the chain walk is shared with `audit verify`

`verify <destination>` checks payload vs manifest by default; `--root`
checks a live (restored) store root against the same manifest. Two layers:

1. **Completeness**: every manifest key present, sha256 equal → missing or
   mismatched keys are each named on stderr (exit 1).
2. **Consistency**: when audit objects are present, walk the hash chain in
   ascending parsed-`seq` order — the current position-keyed zero-padded
   keys sort lexicographically the same as numerically, legacy
   `<seq>-<uuid>.json` keys are parsed numerically, and `head.json` is a
   mark rather than an event: excluded from the walk, still required for
   completeness (per add-ha-control-plane D4, which refined
   add-durable-control-plane-state's key format) → a break is named
   (exit 1). This catches what checksums cannot: a byte-faithful backup
   of an *already-broken* trail (disaster mid-append, partial manual copy
   before backup).

The chain walk is extracted from `audit.verify()` to accept an explicit
event location and reused by both commands — `offtake audit verify` keeps
its observable contract (0/1/2, `audit/spec.md` "tamper-evident and
verifiable from the CLI") unchanged. Exit codes follow `cli_core.py`:
0 verified, 1 gaps/breaks named, 2 missing manifest or unreachable store.

### D5: Command wiring follows the established CLI pattern

A `backup` subparser group in `cli_parser.py` (beside `artifacts` at line
251 and `audit` at line 393) with `set_defaults(func=…)` dispatch, logic in
a `cli_backup.py` module beside `cli_ci.py`/`cli_credentials.py`. No new
flags conventions: `--to`/`--root` reuse the `artifacts` group's naming.

### D6: The runbook lives in `docs/backup-recovery.md`, linked from the boundary

The `docs/kubernetes.md` boundary section keeps its prose and scratch table
and gains a link; `docs/architecture.md`'s command list (near
`artifacts ensure`/`push`, line 261) gains `offtake backup`. The
runbook's three procedures each end in the spec's named check, plus the
operator drill section mirroring the CI rehearsal. Docs gate:
`mise run docs-build` (`mise.toml:28`).

## Risks / Trade-offs

- [Backup is per-key consistent, not a cross-key transaction: an event
  written mid-walk may be absent from the manifest] → each object is
  captured whole, so the backup is self-consistent by construction; the
  single control-plane writer and append-only audit make the window
  harmless, and RPO is bounded by backup cadence — accepted, and stated in
  the runbook.
- [Sha256 over a large store makes `create`/`verify` slow] → streamed
  per-object hashing with no full materialization (D2); if run history
  under `runs/` dominates, that is the operator's cue to scope lifecycle
  first — a future `--exclude` is additive, no spec change.
- [Chain-walk extraction touches `audit.py` during another in-flight
  change's audit migration] → the extraction is a pure refactor to an
  explicit-location parameter; `audit`'s spec scenarios pin the observable
  CLI contract both changes keep.
- [Operator verifies the wrong root (e.g., the live store instead of the
  restore target)] → manifest records the source root and every command
  prints the target it actually checked; mismatch is a documented runbook
  stop.
- [Durable-state change slips] → this change depends on it (proposal.md);
  `create`/`restore`/`verify` are root-agnostic and land safely after it,
  but no earlier — the rehearsal's role/credential/approval reads only
  exist once state lives at the root.

## Migration Plan

1. `add-durable-control-plane-state` has landed (archived 2027-01-02);
   its store root is this change's unit of backup.
2. Ship the command group + tests; docs runbook and boundary link ship in
   the same change (the check exists because the runbook references it).
3. Rollback: the CLI group is additive — revert the commit; no data it
   writes lives inside any store root (destinations are operator-chosen),
   so nothing else changes.

## Open Questions

None — the DB-dump fork (product command vs. operator tooling) is resolved
in D1 with the dependency constraint stated, and backup cadence/retention
is explicitly the operator's, matching how `docs/architecture.md` already
assigns `runs/` lifecycle to the store.
