# Proposal

## Why

The control plane is a single-writer process by assumption, and
`add-durable-control-plane-state` (its own non-goal, design.md line 42)
explicitly leaves concurrency out of scope: it makes state survive a
*restart*, not *concurrent* control planes. Every remaining coordination
point lives in process memory or under process-local locks — sessions
(`src/offtake/auth.py:41`), the login throttle (`auth.py:43`), OIDC
sign-in state (`src/offtake/oidc.py:56`), pending device registrations
("process-local by design", `src/offtake/grants.py:41`), approval
decisions under `threading.Lock` (`src/offtake/approvals.py:41`, whose
archived design promises "exactly-once decisions for the single
control-plane process"), the audit chain append
(`src/offtake/audit.py:61,171`), and develop's slot semaphore and
per-identity locks (`src/offtake/develop.py:157-159`). The Helm chart
already renders any `uiApi.replicaCount`
(`charts/offtake/templates/ui-api-deployment.yaml:15`) with soft
anti-affinity (`values.yaml:128`), so an operator can already ask for two
replicas today — and would get broken logins, broken OIDC callbacks, a
forked audit chain, and doubled develop slots.

## What Changes

**Phasing choice, stated up front.** "Run the control plane with more
than one replica" splits honestly into two slices:

1. **Phase 1 — replica-safe request handling (THIS change):** no
   request's correctness may depend on which replica serves it, and no
   write to shared operational state may rely on an in-process lock. This
   is the prerequisite: scaling replicas before it ships is simply broken
   (a session minted on replica A is rejected by replica B).
2. **Phase 2 — deploy N replicas (recorded follow-up, NOT part of this
   change):** defaults and acceptance — chart/compose replica guidance,
   PodDisruptionBudget, two-replica end-to-end acceptance, docs, and any
   `k8s-deployment` spec delta.

I scope THIS change to phase 1 and record phase 2 as a follow-up because
the deployment knobs already exist (`ui-api-deployment.yaml`,
`values.yaml:127,142`) while the correctness gap does not; bundling
operations and acceptance into the same change would span nine
capabilities and obscure the single idea this change is about: *state
that request handling depends on becomes shared, and read-modify-write of
it becomes atomic across processes.* Phase 2 is mostly verification and
docs once phase 1 lands, and it can be scheduled against a working
system.

What phase 1 changes:

- **Sessions, OIDC sign-in state, and failed-attempt counters become
  cluster-visible** instead of in-process dicts: a session established
  (or ended) on one replica is honored (or refused) on every replica;
  the throttle's limit counts failures across all of them; an OIDC
  `authorize`/`callback` pair may be served by different processes.
- **Pending device registrations become cluster-visible** (TTL-bound,
  still expiring): the CLI's poll and the admin's approve may be served
  by a different process than the one that created the request.
- **Approval decisions become exactly-once across processes**: the
  in-process lock is replaced by a conditional (compare-and-swap) update
  of the approval record, so concurrent decisions yield one winner and a
  409 `already_decided` for the loser.
- **Audit sequence allocation becomes concurrency-safe**: strictly
  increasing, contiguous positions and an unbroken hash chain under
  concurrent appends from separate processes.
- **Develop's per-identity serialization becomes cross-process**, so
  same-identity previews on different replicas still never collide on a
  single-writer workspace; the global slot bound is documented as
  per-process.
- **One shared write discipline in `control-plane-state`**: conditional
  update (create-if-absent / ETag-matched put) is the primitive that
  replaces every in-process lock over shared records — roles, grants,
  credentials, throttle counters, approvals — so lost updates between
  replicas are impossible. This adds to the `control-plane-state`
  capability that `add-durable-control-plane-state` introduces; that
  change is a declared dependency.
- **No deployment change in phase 1**: compose and the chart keep their
  current defaults (1 replica); nothing an operator runs today changes
  behavior. Single-replica operation stays fully supported.

## Capabilities

### New Capabilities

- (none — this change extends the capability introduced by its
  dependency `add-durable-control-plane-state` rather than creating a
  new boundary)

### Modified Capabilities

- `login`: sessions, OIDC sign-in state, and the failed-attempt throttle
  must hold their existing guarantees when requests for one flow land on
  different control-plane processes.
- `dev-proxy`: the device-approval flow must complete when its
  create/poll/approve steps are served by different processes.
- `prod-apply`: exactly-once approval decisions under concurrent decision
  requests on separate processes (the in-process-lock serialization the
  archived design recorded for "the single control-plane process").
- `audit`: append-only sequence and chain guarantees hold for appends
  issued concurrently by separate processes.
- `develop`: per-identity execution serialization holds across processes.
- `control-plane-state` (capability introduced by the dependency change
  `add-durable-control-plane-state`, not yet in `openspec/specs/`):
  concurrent read-modify-write of a shared record is atomic across
  processes — one requirement added on top of that change's durability
  and visibility requirements.

## Impact

- **Code**: `src/offtake/auth.py` (session + throttle dicts → store
  records), `src/offtake/oidc.py` (`_AUTH_REQUESTS` → store with TTL),
  `src/offtake/webapi/auth.py` (device-request throttle path shares the
  same counter), `src/offtake/grants.py` (`_PENDING` → TTL-bound store
  records; grant mutations via atomic update), `src/offtake/approvals.py`
  (`_lock` → conditional record update), `src/offtake/audit.py`
  (sequence allocation via create-if-absent), `src/offtake/develop.py`
  (cross-process per-identity lease), `src/offtake/rbac.py` /
  `src/offtake/credentials.py` (role/credential mutations via atomic
  update), and the store helper beside `artifacts.py` gaining
  conditional-write operations.
- **Configuration**: no new knobs required for correctness; a
  boot-time probe may report that the configured store lacks
  conditional-write support (fail-closed, mirroring the chart's
  `config-guard.yaml` posture). No new runtime dependencies (boto3
  already in the approved list, AGENTS.md:106).
- **Dependency**: blocked on `add-durable-control-plane-state` (4
  artifacts complete) landing first — this change's deltas assume its
  store-backed state.
- **Follow-up (phase 2, not in this change)**: `k8s-deployment` delta,
  replica defaults, PDB, compose `--scale` guidance, two-replica e2e
  acceptance, `docs/kubernetes.md` HA section.
- **Tests**: two-process tests against one store root (the pattern
  `add-durable-control-plane-state` tasks already use) become the
  primary acceptance surface; existing single-process tests keep passing
  unchanged.
