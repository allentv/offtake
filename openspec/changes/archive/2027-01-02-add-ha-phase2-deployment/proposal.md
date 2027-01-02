# Proposal

## Why

Phase 1 (`add-ha-control-plane`) made request handling replica-safe and
deliberately split itself: "Phase 2 — deploy N replicas (recorded
follow-up, NOT part of this change): defaults and acceptance —
chart/compose replica guidance, PodDisruptionBudget, two-replica
end-to-end acceptance, docs, and any `k8s-deployment` spec delta"
(proposal.md, "What Changes"). The deployment knob exists —
`uiApi.replicaCount` renders at
`charts/offtake/templates/ui-api-deployment.yaml:15` from
`charts/offtake/values.yaml:160` (default `1`) — but everything that
makes N replicas an *operable* deployment is unspecified: no
PodDisruptionBudget template exists
(`charts/offtake/templates/` has no PDB), the rollout uses whatever
Kubernetes defaults apply while both probes hit the constant liveness
`/api/health` (`ui-api-deployment.yaml:53-64`,
`src/offtake/webapi/app.py:175-176`), termination/drain behavior is
unrecorded, and nothing proves two replicas actually serve one state.
`docs/kubernetes.md:256-257` still lists PodDisruptionBudgets as an
MVP-SCOPE deferral, and `MVP-SCOPE.md:52` lists "HA" the same way —
now that phase 1 removes the correctness blocker, the deferral is the
gap.

## What Changes

This change is **phase 2: the deployment half of HA — actually running
N replicas.** It specifies the deployment contract, not request-handling
correctness (phase 1 owns that):

- **Replica defaults and "safe minimum" defined.** The chart's default
  `uiApi.replicaCount` becomes `2` (values.yaml:160 today: `1`), and the
  spec states what the number means: correctness holds at any N ≥ 1
  (phase 1's guarantee — single-replica stays fully supported), while
  *high availability* means N ≥ 2 so that one replica can be unavailable
  (disruption or rollout) and one still serves. Override stays
  values-driven (`uiApi.replicaCount`), which the existing k8s-deployment
  scenario "Component scale is values-driven" already pins.
- **PodDisruptionBudget.** A new chart template renders a PDB selecting
  the ui-api pods with `minAvailable: 1` whenever replicas ≥ 2, so a
  voluntary disruption (node drain, `kubectl drain`) can never take the
  control plane to zero ready endpoints. This lifts the documented
  deferral at `docs/kubernetes.md:257`. At replicas = 1 no PDB renders —
  single-replica installs claim no HA and must not block maintenance.
- **Rollout strategy and the readiness gate.** The ui-api Deployment
  pins a `RollingUpdate` strategy of `maxUnavailable: 0` /
  `maxSurge: 1`, so a rollout never reduces ready replicas below the
  configured count, and a replica joins the Service endpoints only when
  it is *ready to receive traffic*: the readiness probe switches from
  the constant liveness `/api/health` (`ui-api-deployment.yaml:53-57`)
  to the dependency-aware readiness endpoint defined by
  `add-control-plane-observability` (`GET /api/health/ready`, 200
  `ok`/`degraded` = ready, 503 `unavailable` = not ready). This change
  references that contract; it does not re-specify its semantics or its
  auth rules.
- **Graceful drain on termination.** On SIGTERM a replica stops
  receiving new requests, finishes the ones in flight (which is where
  synchronous audit appends happen — `src/offtake/audit.py` `emit` →
  `_append` inline, `audit.py:155-176`), and exits within
  `terminationGracePeriodSeconds`; an interrupted long develop
  execution is recovered by phase 1's per-identity lease TTL
  (`add-ha-control-plane` design D5), never by a second replica running
  concurrently. uvicorn's shutdown already drains connections
  (`src/offtake/webapi/server.py:34`) — this change pins the contract
  and the chart values, not new application machinery.
- **Two-replica acceptance, concretely.** A repeatable verification with
  named steps: render assertions (`helm template` shows replicas 2, the
  PDB, `maxUnavailable: 0`, the readiness path) plus a two-replica e2e
  walk — sign in against replica A's address, use the session against
  replica B's, decide an approval on B and observe it on A, append
  audit events through both and run `offtake audit verify` (exit 0),
  then roll one replica and repeat the session check. Not "it works".
- **Compose is explicitly out of scope** (justified in design.md D5):
  compose remains a single-ui-api dev topology; no `--scale` contract,
  no docs promise.
- **`k8s-deployment` delta, additions only**: five new requirements
  (defaults/safe minimum, disruption budget, rollout readiness, drain,
  two-replica acceptance). No existing requirement is modified —
  notably `add-durable-control-plane-state` is already modifying "The
  deployment persists no state", and this change does not touch it.

Explicitly **not** covered (so phase 2 does not swallow unphased work):
HPA/autoscaling, scheduler/webserver/proxy HA or their PDBs, Airflow
remote execution, cluster-wide develop capacity limits (phase 1's
per-process semaphore × replicas stands), ingress/LB session affinity
as a mechanism, metrics/alert wiring (owned by
`add-control-plane-observability` and `run-alerting`), and
backup/recovery (owned by `add-backup-and-recovery`).

## Capabilities

### New Capabilities

- (none — the contract belongs to the existing `k8s-deployment`
  capability: it already owns replica counts as values, render
  validation, and the zero-PVC posture)

### Modified Capabilities

- `k8s-deployment` — five ADDED requirements: replica default and safe
  minimum, PodDisruptionBudget, rollout strategy with a
  dependency-aware readiness gate, graceful termination drain, and a
  two-replica shared-state acceptance check. Existing requirements
  (including "The deployment persists no state", being modified by
  `add-durable-control-plane-state`) are untouched.

## Impact

- **Chart**: new `charts/offtake/templates/poddisruptionbudget.yaml`;
  `charts/offtake/templates/ui-api-deployment.yaml` (replicas default,
  `strategy` block, readinessProbe path/headers per design D3);
  `charts/offtake/values.yaml` (`uiApi.replicaCount: 2` at line 160,
  PDB toggle/`minAvailable`, `terminationGracePeriodSeconds`);
  `charts/offtake/Chart.yaml` version bump (its line 5 rule).
- **Docs**: `docs/kubernetes.md` — "Scaling and limits" (lines 244-257)
  gains the HA subsection and drops PDBs from the deferral list; a
  two-replica acceptance walkthrough. `MVP-SCOPE.md:52` HA deferral
  wording updated to exclude control-plane replicas.
- **Verification**: render-assertion tests (alongside the chart's
  existing `helm lint`/`helm template` CI requirement) and a scripted
  two-replica acceptance (kind or compose-two-process form, design D6).
- **Code**: none expected — phase 1 delivered the shared-state
  behavior; drain relies on uvicorn's existing graceful shutdown.
  Application changes only if acceptance finds a gap (recorded as a
  finding, not pre-built).
- **Dependencies**: hard — `add-durable-control-plane-state` (shared
  store) and `add-ha-control-plane` (conditional writes; phase 1),
  both archived first per workflow; coordination —
  `add-control-plane-observability` (readiness endpoint contract; its
  spec pins readiness admin-only while kubelet probes cannot
  authenticate, a required cross-change item resolved in design D3).
