# Design

## Context

Phase 1 (`add-ha-control-plane`) made every request-serving state
shared and conditionally written, and recorded phase 2 — this change —
as its follow-up ("Phase 2 (recorded in proposal.md): open the separate
follow-up change for replica defaults, PDB, drain/readiness,
two-replica e2e acceptance, `k8s-deployment` delta, and docs", its
tasks.md "Workflow follow-up"). The deployment surface it left alone:

- `charts/offtake/templates/ui-api-deployment.yaml:15` renders any
  `uiApi.replicaCount` from `charts/offtake/values.yaml:160` (default
  `1`), with soft pod anti-affinity when `uiApi.antiAffinity` is set
  (`values.yaml:161`, template lines 30-40). There is **no** PDB
  template in `charts/offtake/templates/`, no `strategy` block, and
  both probes hit the constant liveness `GET /api/health`
  (`ui-api-deployment.yaml:53-64`; the handler is hardcoded
  `{"status": "ok"}`, `src/offtake/webapi/app.py:175-176`).
- The chart's Service fronting ui-api (`ui-api-service.yaml:10-12`,
  port 8081) and the packaged entrypoint (`config/caddy/Caddyfile:6`,
  `reverse_proxy ui-api:8081`) both route to whatever pods the
  Deployment says are ready — readiness is therefore *the* traffic
  gate, and today it only proves the process answers HTTP.
- `docs/kubernetes.md:244-257` documents the scaling knobs and lists
  "PodDisruptionBudgets and HPA" as recorded MVP-SCOPE deferrals
  (`MVP-SCOPE.md:52` lists "HA" the same way); the stateless-scaling
  claim already rests on `add-durable-control-plane-state` moving all
  operational state to the store.
- Termination: ui-api is `uvicorn.run(app, ...)`
  (`src/offtake/webapi/server.py:34`), which drains connections on
  SIGTERM; audit appends are synchronous inside the request handler
  (`src/offtake/audit.py` `emit` → `_append`, lines 155-176); develop
  executions run up to 120 s under phase 1's per-identity lease
  (`add-ha-control-plane` D5: TTL > execution bound, stealable when
  expired).
- Readiness with real dependency checks is specified — but in a
  sibling change: `add-control-plane-observability` defines `GET
  /api/health/ready` (200 `ok`/`degraded`, 503 `unavailable`) as a new
  `control-plane-observability` capability. This change references
  that contract only.

Declared dependencies (apply order): `add-durable-control-plane-state`
(shared store — already archived-phase sibling with 4/4 artifacts) →
`add-ha-control-plane` (phase 1 correctness, 4/4 artifacts) → **this
change**; `add-control-plane-observability` is a referenced dependency
for the readiness endpoint (coordination, see D3/R2).

## Goals / Non-Goals

**Goals:**

- A chart that ships HA-by-default for the control plane: 2 replicas,
  a disruption budget, a rollout that never drops ready capacity, and
  a readiness gate that reflects dependency health.
- A drain contract for terminating replicas (in-flight requests, audit
  appends, interrupted develop executions) pinned in the spec.
- A repeatable, named acceptance that proves two replicas serve one
  state — chart render assertions plus live cross-replica checks.
- An honest boundary: everything this change does *not* phase in is
  named in the proposal's "Explicitly not covered" list.

**Non-Goals:**

- Compose scale-out (D5): compose stays a one-ui-api dev topology.
- HPA/autoscaling, and PDBs/HA for proxy, Airflow webserver, and the
  scheduler singleton (its LocalExecutor double-execution constraint,
  `docs/kubernetes.md:250-252`, is untouched).
- Cluster-wide develop capacity limits — phase 1 deliberately left the
  slot semaphore per-process (total = slots × replicas); capacity
  planning is an operator concern documented here, not a spec change.
- Session affinity at the ingress/LB — phase 1 proved it is not needed
  for correctness, so this change does not configure any.
- Metrics/alert wiring and backup/recovery (owned by
  `add-control-plane-observability` / `run-alerting` and
  `add-backup-and-recovery`).

## Decisions

### D1: Default `uiApi.replicaCount` becomes 2; "safe minimum" is defined, not implied

The safe minimum means two distinct things, both now explicit in the
spec: (a) *correctness* holds at any N ≥ 1 — phase 1's guarantee,
single-replica stays fully supported; (b) *high availability* requires
N ≥ 2, because only then can one replica be unavailable (voluntary
disruption or rolling update) while another serves, and only then is a
disruption budget meaningful. The default flips 1 → 2
(`values.yaml:160`).

**Alternatives:** (a) keep default 1 and add an `ha.enabled` profile —
rejected: two knobs for one fact, when `uiApi.replicaCount` already is
the knob and the existing spec scenario "Component scale is
values-driven" pins override behavior; (b) default to 3 — rejected:
there is no quorum/consensus protocol to protect (leadership election
was explicitly rejected in phase 1 D1(c)), so the third replica buys
nothing until HPA exists; (c) keep 1 and document "set 2 for HA" —
rejected: phase 2 exists precisely to stop making operators opt into
the safe configuration. **Trade-off accepted:** upgrades apply the new
  default (one extra pod at `values.yaml:163-165` resource requests);
documented in the migration plan, and `uiApi.replicaCount: 1` remains
a supported, clearly-labeled non-HA setting.

### D2: One PDB, `minAvailable: 1`, rendered only at replicas ≥ 2

A new `poddisruptionbudget.yaml` template renders a PDB selecting the
ui-api selector labels with `minAvailable: 1` **iff**
`.Values.uiApi.replicaCount >= 2`. `minAvailable: 1` states the actual
invariant — never zero ready control-plane pods — and at N=2 equals
`maxUnavailable: 1` while staying correct if an operator scales higher
(it then allows N-1 evictions, which `maxUnavailable: 1` also allows,
but `minAvailable` keeps the "at least one serves" reading). At
replicas = 1 no PDB renders: a lone replica must never block `kubectl
drain`, and no HA is claimed there.

**Alternatives:** (a) `maxUnavailable: 1` unconditionally — rejected:
with 1 replica it rounds to a budget that permits total outage (the
deferral we are lifting), and rendering any PDB at N=1 blocks
maintenance for an install that admits it is not HA; (b) PDB for every
component (proxy/webserver too) — rejected: out of the stated scope
(the control plane is what phase 1 made replica-safe); recorded as
follow-on, not silently included; (c) label the PDB
`minAvailable: 50%` — rejected: percentage of 2 is 1, of 3 is 2 —
turns one allowed disruption into zero at N=3 for no benefit.
**Accepted trade-off:** the PDB does not protect against node crash,
cluster outage, or forced (unmanaged) termination — that residual risk
is what `uiApi.antiAffinity` (preferred, `values.yaml:161`; never
blocking scheduling) and the surge strategy partially cover.

### D3: Readiness gate = `control-plane-observability`'s `/api/health/ready`, with probe access as an explicit cross-change coordination

The ui-api `readinessProbe` switches from `/api/health`
(`ui-api-deployment.yaml:53-57`) to `GET /api/health/ready` as defined
by `add-control-plane-observability` (200 `ok`/`degraded` = ready,
503 `unavailable` = not ready — re-specified there, referenced here),
and the Deployment pins `strategy: RollingUpdate` with
`maxUnavailable: 0`, `maxSurge: 1` so a rollout adds before it
removes. Boot-time fail-closed gates from the dependencies
(`add-ha-control-plane` D1's conditional-write probe; `add-durable-
control-plane-state` D6's fail-closed reads) mean a pod that cannot
serve does not start serving; readiness covers the *runtime* case
(store or audit goes away after boot) that liveness cannot see.

**The coordination problem, stated openly:** that capability's spec
pins readiness as authenticated — "Unauthenticated readiness probe
rejected" (`add-control-plane-observability` spec, "Readiness and
metrics require authentication") — while a kubelet HTTP probe carries
no credentials, Kubernetes probe `httpHeaders` accept only literal
strings (no `valueFrom`), and the `k8s-deployment` spec forbids
literal credential values in rendered manifests. So the probe cannot
authenticate compliantly, and the endpoint cannot be read
unauthenticated as currently specified. **Resolution chosen:** the
orchestrator-readiness amendment belongs to the capability that owns
the endpoint's auth rules — this change surfaces it as a required
coordination item against `add-control-plane-observability` (its owner
adds an orchestrator-probe access path, e.g. status-code-only 200/503
for unauthenticated probe requests, or an equivalent) rather than
editing a sibling's artifacts or re-specifying readiness here.
**Trade-off:** until that lands, the probe path switch cannot ship,
so the chart's probe stays on `/api/health` and this change's readiness
requirement is a hard dependency on the coordination (recorded in
R1 — not a silent deferral). **Alternatives rejected:** bearer token
in probe headers (literal credential → violates the existing
"Default rendering contains no secrets" requirement); exec probe with
a minted machine credential (breaks the existing "Install with
configured services → workloads become ready" scenario: fresh install
could never pass readiness before an admin mints a token); keeping
liveness as the readiness gate (specifies nothing — the current,
insufficient state).

### D4: Drain is bounded by `terminationGracePeriodSeconds`; long executions recover via lease, not via waiting

On SIGTERM uvicorn drains open connections, so requests in flight —
including their synchronous audit appends (`audit.py:155-176`) —
complete before process exit; the chart sets
`terminationGracePeriodSeconds` explicitly (value knob, default 30 s)
so the drain window is a contract, not an implicit default. A develop
execution can outlive 30 s (120 s bound, phase 1 D5), so shutdown
does **not** wait for it: the pod exits at grace, and phase 1's lease
TTL makes the abandoned execution recoverable — the identity lease is
stealable once expired, and the old process is gone, so the
single-writer workspace invariant is preserved by construction. No
`preStop` sleep: the Service/endpoint removal plus surge pod
(`maxUnavailable: 0`) already covers the hand-off at this product's
scale.

**Alternatives:** (a) set grace > 120 s so every rollout waits out the
slowest preview — rejected: penalizes every deploy to protect an
exception, and eviction (D2's drain) has its own bounded budget;
(b) a draining flag that rejects new develop starts while finishing
in-flight ones — rejected: SIGTERM already stops the listener, so the
window where a new develop request arrives is zero, and phase 1's
lease covers everything after; (c) application-level drain code —
rejected: uvicorn already implements connection draining; there is no
gap to build against.

### D5: Compose stays single-instance; the contract is k8s-only

Compose remains one `ui-api` (`docker-compose.yml:168`) with no scale
promise, documented as non-HA alongside the chart's. Justification:
every mechanism this change specifies — disruption budgets, rolling
strategy, readiness-gated endpoints, graceful termination windows — is
an orchestrator feature compose does not implement; compose's
`docker compose up --scale ui-api=2` would be mechanically possible
(ui-api publishes no host port — only the proxy at
`docker-compose.yml:9` and rustfs at 283 do — and Caddy resolves the
service by name, `config/caddy/Caddyfile:6`) but would run against
single-writer bind mounts (`./volumes/state`,
`docker-compose.yml:268`) with no acceptance surface for any of the
above. Compose's audience is local dev (MVP-SCOPE §5, "everything
under docker compose"); pretending it is an HA topology would create a
second, unowned contract.

**Alternatives:** (a) cover `--scale` with a documented compose HA
path — rejected: it would promise disruption/rollout/drain semantics
compose cannot deliver, i.e. exactly the "silently swallowed unphased
work" this change must avoid; (b) retire compose state mounts and
claim scale support — that is `add-durable-control-plane-state`'s
migration, not this change's; (c) say nothing about compose —
rejected: silence invites reading the k8s HA contract as universal, so
the non-scope is stated in the proposal and design.

### D6: Acceptance = render assertions + a scripted two-replica cluster walk

Two layers, both named in the spec, both scripted (repeatable, not
"it works"):

1. **Render assertions** (CI, alongside the chart's existing `helm
   lint`/`helm template` requirement): default render carries
   `replicas: 2`, the PDB with `minAvailable: 1`, `maxUnavailable: 0`,
   and the readiness path; `uiApi.replicaCount: 1` render carries
   `replicas: 1` and no PDB.
2. **Live checks** on a disposable cluster (kind) with the chart
   installed against an in-cluster object store: sign in directly
   against pod A's address, replay the session cookie against pod B's
   address (authorizes — phase 1's store-backed sessions); decide a
   pending approval through A, read it through B; append audit events
   alternating A/B, `offtake audit verify` exits 0; `kubectl drain`
   with two replicas is blocked by the PDB after the first eviction
   (assert the drain stalls), then scale to 1 and observe it proceed;
   roll the deployment and repeat the session check against the
   replacement pod.

**Alternatives:** (a) reuse phase 1's two-process tests as the
acceptance — rejected: they prove request handling, not the deployment
contract (probes, PDB, rollout, drain are exactly what they do not
exercise); (b) compose `--scale` acceptance — rejected with D5;
(c) multi-node kind to prove anti-affinity — deferred with HPA: the
soft anti-affinity preference (`values.yaml:161`) never
blocks scheduling, so node spread adds no pass/fail signal today.

## Risks / Trade-offs

- [`add-control-plane-observability` pins readiness admin-only while
  kubelet probes are unauthenticated (D3)] → surfaced as a required
  coordination item against that change's owner (amend its guard/spec
  with an orchestrator-probe access path); this change's probe-switch
  task is blocked until it lands, recorded openly rather than
  re-specifying readiness or embedding a literal credential. **This is
  a cross-change conflict and is reported, not edited.**
- [`add-durable-control-plane-state` is already modifying
  `k8s-deployment`'s "The deployment persists no state" requirement
  (its specs/k8s-deployment/spec.md)] → this change adds requirements
  only and touches neither that requirement nor its scenarios; the
  acceptance's "roll one replica and re-check" leans on their
  "Operational state survives rescheduling" scenario, so their change
  archives first. No file overlap.
- [Default flip 1 → 2 surprises an upgrading operator] → documented in
  the migration plan and `docs/kubernetes.md`; `uiApi.replicaCount: 1`
  remains supported; resource delta is one pod at 100m/192Mi requests
  (`values.yaml:163-165`).
- [HA claim reads broader than it is: the proxy entrypoint and
  Airflow stay single-replica] → proposal's not-covered list names
  them; the spec's requirements are scoped to the ui-api control
  plane; `proxy.replicaCount` already exists as a value
  (`values.yaml:225`) for operators who need it.
- [Two replicas multiply develop capacity (slots × 2) and double
  store-read load] → phase 1 already documents the per-process
  semaphore as capacity, not correctness; the per-request read cost is
  phase 1's measured-then-cached concern, unchanged here.
- [PDB blocks a legitimately needed maintenance eviction after
  scale-down races] → `minAvailable: 1` allows evicting down to one
  pod always; reaching zero requires scaling to 1 first (which removes
  the PDB by D2), a one-command, explicit act.
- [kind-based acceptance is the slowest task and cluster-flaky] → it
  runs as a scheduled/manual CI job with deterministic asserts (drain
  blocked / session cross-authorized / verify exit 0), while render
  assertions run on every chart change per the existing validation
  requirement.

## Migration Plan

1. Land dependencies in order: `add-durable-control-plane-state`,
   then `add-ha-control-plane`, then the readiness-access coordination
   with `add-control-plane-observability` (D3), then this change.
2. Chart diff (new PDB template, strategy block, defaults, grace
   period, probe path) with render assertions added to CI first.
3. `helm upgrade` an existing release: replicas 1 → 2 automatically
   (documented); verify both pods Ready, PDB present, existing
   single-entrypoint behavior unchanged (`Install, upgrade, and
   uninstall are declarative lifecycle operations` requirement).
4. Run the two-replica acceptance (D6) against a disposable cluster.
5. Rollback: `helm rollback` restores the previous chart (1 replica,
   no PDB); store state is untouched (no new keys, no schema) — the
   no-PVC and lifecycle requirements keep external data unmodified.

## Acceptance findings

- **`documents.list_keys` listed nothing on bucket-root `s3://` stores**
  (found while scripting the two-replica acceptance against the running
  stack): a root like `s3://bucket` plus a key prefix built the listing
  prefix as `/approvals/`, a leading slash that matches no object, while
  `get`/`put` on the same keys succeeded. Every list endpoint
  (`GET /api/apply-requests`, device/role listings, the audit chain
  listing) read empty on exactly the fixture topology this acceptance
  installs (`s3://offtake-artifacts`, no path prefix). Fixed in
  `documents.list_keys` by joining the parts without a leading slash,
  with a bucket-root regression test — the proposal's Impact clause
  allows this ("if acceptance found an application gap, it is recorded
  and scoped in, not pre-built"); no spec change, because the store
  contract already requires identical keys on both backends.

## Open Questions

None. The one genuine cross-change unknown (probe authentication,
D3) changes neither this change's specs nor its task breakdown — it is
a coordination item against another change's artifacts and is recorded
as a risk with its resolution path, per the stated decision.
