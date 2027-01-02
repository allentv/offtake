# Tasks

## 1. Replica defaults and render assertions

- [x] 1.1 Flip the default `uiApi.replicaCount` from 1 to 2 in
  `charts/offtake/values.yaml` (line 160) with a comment stating the
  safe minimum from design D1 (correctness at any N ≥ 1; HA at N ≥ 2).
  Verify: `helm template charts/offtake` renders the ui-api Deployment
  with `replicas: 2`.
- [x] 1.2 Add a render-assertion script (alongside the chart's existing `helm lint` / `helm template` CI requirement) asserting:
  default render → ui-api `replicas: 2`; `--set uiApi.replicaCount=3`
  → 3; `--set uiApi.replicaCount=1` → 1. Verify: the script exits 0
  against the current chart and fails if the default is reverted.
- [x] 1.3 Update `docs/kubernetes.md` "Scaling and limits" (lines
  244-249) to state the new default and the safe-minimum definition,
  and update `MVP-SCOPE.md:52` so the HA deferral no longer covers
  control-plane replicas. Verify: the documented `helm template`
  commands show the values stated in the docs.

## 2. PodDisruptionBudget

- [x] 2.1 Add `charts/offtake/templates/poddisruptionbudget.yaml`
  rendering a PDB that selects the ui-api pods with
  `minAvailable: 1`, gated on `.Values.uiApi.replicaCount >= 2`
  (design D2), plus a `uiApi.pdb` enable/disable value defaulting on.
  Verify: render assertions extended in task 1.2 — default render
  contains the PDB with `minAvailable: 1` selecting ui-api labels;
  `--set uiApi.replicaCount=1` renders no PDB; `helm lint` passes.
- [x] 2.2 Bump `charts/offtake/Chart.yaml` version per its line 5
  rule. Verify: `helm lint` and `helm template` both succeed.
- [x] 2.3 Update `docs/kubernetes.md` so PodDisruptionBudgets leave the
  recorded-deferral sentence (lines 256-257) and the HA subsection
  documents the budget's scope (ui-api only, `minAvailable: 1`,
  removed at replicas 1). Verify: the docs no longer list ui-api PDBs
  as deferred and match the rendered output.

## 3. Rollout strategy and readiness gate

- [x] 3.1 Resolve the cross-change coordination from design D3 with
  `add-control-plane-observability`'s owner: its spec pins
  unauthenticated `GET /api/health/ready` as rejected while a kubelet
  HTTP probe cannot authenticate (probe headers cannot reference
  Secrets; manifest literals are forbidden by the `k8s-deployment`
  no-credential rule). Land an orchestrator-probe access path in that
  capability (its artifacts, not this change's). Verify: an
  unauthenticated readiness request returns the status code the probe
  needs (200 ready / 503 not ready) per the agreed contract — this
  change's task 3.2 is blocked until this passes.
- [x] 3.2 In `charts/offtake/templates/ui-api-deployment.yaml`: add
  `strategy: RollingUpdate` with `maxUnavailable: 0` /
  `maxSurge: 1` and switch the readinessProbe path from `/api/health`
  to `/api/health/ready` (livenessProbe stays on `/api/health`).
  Verify: render assertions extended in task 1.2 — default render
  carries the strategy block and the readiness path; `helm lint`
  passes.
- [x] 3.3 Live-verify the readiness gate on a disposable cluster
  (kind): a started ui-api pod becomes Ready only when readiness
  answers 200, and stopping the object store flips it to not-ready
  while liveness keeps the pod alive. Verify: the observed probe
  transitions match the `control-plane-observability` readiness
  contract (200/503), scripted as part of task 5.1's setup checks.

## 4. Graceful drain

- [x] 4.1 Add a `uiApi.terminationGracePeriodSeconds` value (default 30) wired into the pod spec, per design D4. Verify: render assertion in task 1.2 shows the configured grace period; default
  render matches the documented value.
- [x] 4.2 Live-verify the drain contract on the disposable cluster: a
  rolling update terminates a replica while it serves a slow request;
  the request completes and its audit event is present in the shared
  store (`offtake audit verify` exits 0) before the old pod exits,
  and the remaining replica served the intervening traffic. Verify:
  scripted check passes as part of the acceptance run (task 5.2).
- [x] 4.3 Document the drain contract in `docs/kubernetes.md` (what
  finishes within grace, how an interrupted develop execution
  recovers via the phase-1 lease). Verify: the documented behavior
  matches the scripted checks in 4.2/5.2.

## 5. Two-replica acceptance

- [x] 5.1 Write the acceptance script (kind + `helm install` with an
  in-cluster object store) covering the state-sharing checks: both
  ui-api pods Ready; sign in against pod A's address and replay the
  session cookie against pod B's (authorizes); decide an approval
  through A and read it through B; append audit events alternating
  A/B and run `offtake audit verify` (exit 0). Verify: the script
  exits 0 from a clean cluster twice in a row (repeatable, no manual
  steps).
- [x] 5.2 Extend the script with the disruption and rollout checks:
  `kubectl drain` with two replicas stalls after the first eviction
  (PDB blocks it), then succeeds after scaling ui-api to 1 (PDB
  removed); the drain-in-flight check from task 4.2; roll the
  deployment and repeat the cross-replica session check against the
  replacement pod. Verify: the extended script exits 0 from a clean
  cluster.
- [x] 5.3 Wire the acceptance script into CI as a manual/scheduled job
  (render assertions from task 1.2 stay on every chart change).
  Verify: the job runs green from the repository's CI interface.
- [x] 5.4 Publish the acceptance walkthrough in `docs/kubernetes.md`
  (command sequence an operator can re-run). Verify: each documented
  command block runs as written against a fresh kind cluster.

## 6. Integration verification

- [x] 6.1 Run the full existing suite unchanged (single-replica
  parity: phase 1's guarantee — no pre-existing test may fail or
  change) plus the new render assertions. Verify: suite green; the
  diff stays chart/docs/CI-only per proposal Impact — if acceptance
  found an application gap, it is recorded and scoped in, not
  pre-built.
- [x] 6.2 Sweep the final diff against the proposal's "Explicitly not
  covered" list (no HPA, no other components' PDBs, no compose scale
  promise, no affinity config, no metrics/backup edits) and against
  `add-durable-control-plane-state`'s untouched requirement. Verify:
  the sweep finds no scope creep and `openspec validate
  add-ha-phase2-deployment --strict` passes.

## Workflow follow-up

- Apply only after `add-durable-control-plane-state` and
  `add-ha-control-plane` are applied and archived, and after task 3.1's
  coordination with `add-control-plane-observability` lands.
- Archive per the project workflow after review; keep archived
  `specs/` directories.
