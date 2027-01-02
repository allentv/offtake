# Proposal

## Why

`docs/kubernetes.md` §"Persistence and backup boundary" (line 263) ends at a
sentence: *"Those three services are yours to back up"* (lines 267–268) — the
operator's object store, Airflow metadata database, and (for durable builds)
Postgres warehouse — while everything else is explicitly pod-local scratch.
Grepping `backup|restore|disaster` across `docs/` finds no runbook, no restore
procedure, and no way to prove a restore worked. Meanwhile
`add-durable-control-plane-state` (in flight, 4 artifacts complete) moves ALL
control-plane operational state — approvals, roles, device grants, machine
credentials, audit events — under the single store root
`$OFFTAKE_ARTIFACTS_ROOT`, which makes "back up the object store" the single
highest-stakes operator action in the stack and still leaves it a paragraph of
prose, not a procedure with a check.

## What Changes

- **A `backup` CLI command group over the artifact store root** (both
  backends, filesystem and `s3://`, reusing `artifacts.py`'s list/get
  discipline): `create` writes a consistent copy of the root plus a manifest
  recording every key and its checksum; `restore` loads a backup into a root,
  refusing to silently overwrite existing keys; `verify` proves a backup (and
  the store restored from it) is **complete and consistent** — every manifest
  key present with a matching checksum, plus the audit hash chain walked —
  using the project's established exit convention (0 intact, 1 gaps/problems
  named on stderr, 2 missing manifest or unreachable store).
- **An operator recovery runbook** covering all three durable dependencies:
  the store root (product commands above), the Airflow metadata database, and
  the warehouse — each with concrete restore commands and an explicit
  post-restore verification step — plus the `docs/kubernetes.md` boundary
  section pointing at it instead of stopping at "yours to back up".
- **A tested recovery rehearsal**: an automated test that populates a store,
  backs it up, destroys it, restores it, runs verification, and re-observes
  pre-disaster state (a role resolves, a credential authenticates, the audit
  chain verifies, an approval record reads as decided) — recovery that is
  exercised, not assumed.

## Capabilities

### New Capabilities

- `backup-recovery` — the durable-state backup boundary (what must be backed
  up vs. rebuildable scratch), the backup/restore/verify contract over the
  store root, the operator restore procedure for the two operator services,
  and the guarantee that a restore is verified complete and consistent rather
  than assumed.

**Why a new capability rather than extending `k8s-deployment`:** (1) the
boundary is deployment-mode-independent — compose has the same three durable
dependencies (`docker-compose.yml`: `rustfs-data`, `airflow-db-data` volumes,
lines 304–305, plus `./volumes/*` bind mounts) and k8s-deployment's purpose is
scoped to declaring the stack via Helm; (2) the new verifiable behavior is CLI
command behavior (`offtake backup …`), which none of k8s-deployment's six
requirements (lint/template/install semantics) can own; (3)
`add-durable-control-plane-state` is already modifying `k8s-deployment`'s
"The deployment persists no state" requirement — layering a second change onto
the same requirement invites scenario-name collisions for no gain; (4) the
project's spec inventory is capability-granular (`audit`, `ci`, `migration`,
`state-management` …), so `backup-recovery` is a peer, not a new pattern.

### Modified Capabilities

_None._ No existing requirement changes: `k8s-deployment` already pins that
uninstall leaves external data untouched, `audit` already pins the
tamper-evident CLI verification this change reuses, and the boundary prose in
`docs/kubernetes.md` is documentation, not a spec requirement. This change
assumes `add-durable-control-plane-state`'s outcome (one root, both backends,
fail-closed on unreachable) and does not contradict it.

## Impact

- **Depends on** `add-durable-control-plane-state` landing first — the backup
  contract covers "the store root", which only holds *all* control-plane state
  after that change; nothing here moves state or touches the chart's zero-PVC
  rule.
- **Code**: new `backup` command group (registration in
  `src/offtake/cli_parser.py`, implementation beside `cli_commands.py`),
  reusing `artifacts.py` (`artifacts_root`, `is_s3_uri`, `s3_split`,
  `list_objects`, `read_event`) and the `audit.verify()` chain walk; exit
  codes from `cli_core.py` (`EXIT_OK`/`EXIT_DBT_FAIL`/`EXIT_CONFIG`, lines
  18–20).
- **Docs**: new `docs/backup-recovery.md` runbook; `docs/kubernetes.md`
  "Persistence and backup boundary" (line 263) gains a pointer and keeps its
  scratch table; `docs/architecture.md` command list gains `offtake backup`.
- **Tests**: parameterized filesystem/`s3://` tests for create/restore/verify
  plus the end-to-end rehearsal (backup → destroy → restore → verify → state
  observable), following the suite's existing backend parameterization.
- **Out of scope**: backing up rebuildable scratch (Airflow task logs, DuckDB
  warehouse file, per-run CI workspaces — the `docs/kubernetes.md` table),
  object-store lifecycle/retention config (owned by the store, per
  `docs/architecture.md` line 250), and any change to chart rendering.
