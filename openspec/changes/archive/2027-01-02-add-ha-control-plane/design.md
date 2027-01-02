# Design

## Context

`add-durable-control-plane-state` moves operational state into the store
root and makes it *visible* across processes, but its design explicitly
leaves concurrency out ("HA / multi-replica control plane" is its
Non-Goal, design.md line 42; "decisions remain single-writer", its Risks
section). This change owns the remaining gap: everything request-serving
that is still process-local or guarded by a process-local lock.

Inventory of the single-writer assumptions this change replaces (all
re-verified this session):

| State | Today | Breaks at N replicas how |
| --- | --- | --- |
| Sessions | in-process dict, `src/offtake/auth.py:41` | replica B rejects replica A's cookie (401 loop) |
| Login/device/workload throttle counters | in-process dict, `auth.py:43`; used at `webapi/auth.py:39,77,258` | effective limit multiplied by N |
| OIDC sign-in state | in-process dict, `src/offtake/oidc.py:56`, popped at `oidc.py:236` | authorize on A, callback on B → sign-in fails |
| Pending device registrations | in-process dict, "process-local by design", `src/offtake/grants.py:41-43` | poll/approve on B never sees A's request |
| Approval decisions | `threading.Lock` read-check-write, `src/offtake/approvals.py:41,103-166`; archived design promised "exactly-once decisions for the single control-plane process" | two replicas both read `pending` → double decision |
| Audit sequence + chain | `threading.Lock` around read-last/insert, `src/offtake/audit.py:61,171-178` | forked chain / duplicate or gapped `seq` (spec: strictly increasing, no gaps — audit spec "append-only" requirement) |
| Develop slots + identity locks | process-local semaphore/locks, `src/offtake/develop.py:157-159` | N× the global bound; same-identity previews on two replicas collide on the single-writer workspace (develop spec scenario "Same user, two concurrent previews") |
| Role/grant/credential mutations | whole-record RMW under process locks, `rbac.py:120`, `grants.py:39`, `credentials.py:114` | last-writer-wins silently drops a concurrent revoke/edit |

What is already safe after the dependency lands (no work here): record
*visibility* and restart survival (control-plane-state delta), store
reads failing closed (its D6), apply FIFO serialization (an Airflow
pool — `orchestrators/airflow.py:143-145`, scheduler-owned, independent
of ui-api replicas), run state/snapshots/catalog (object store),
in-process caches that are pure caches (`oidc.py:57-58` discovery/JWKS,
`lineage.py:35` parse cache), the audit retention sweep's lock (deletes
are idempotent), and the Airflow scheduler singleton (chart pins
`replicas: 1`, `scheduler-deployment.yaml:16`).

## Goals / Non-Goals

**Goals:**

- Any number of control-plane processes (1..N) sharing one store root
  behave observably as one: sessions, throttles, sign-in flows, approval
  decisions, audit chain, and identity serialization hold their spec'd
  guarantees regardless of which process serves a request.
- Every mutation of shared operational state goes through one
  conditional-write discipline; no in-process lock is load-bearing for
  cross-process correctness.
- Single-replica deployments keep working unchanged, with no data
  migration (sessions and counters were never durable).

**Non-Goals:**

- Phase 2 (recorded follow-up in proposal.md): replica defaults,
  PodDisruptionBudget, drain/readiness, two-replica end-to-end
  acceptance, docs, any `k8s-deployment` delta.
- Cluster-wide *capacity* limits: the develop global slot bound stays a
  per-process semaphore (total bound = slots × replicas); only its
  correctness property (per-identity serialization) becomes global.
- CI worker, Airflow scheduler, and webserver HA — already singleton or
  separately scaled components, unchanged here.
- In-process caching of store reads (rejected by the dependency's D6 for
  staleness; same reasoning applies).
- OIDC discovery/JWKS cache staleness across key rotation — pre-existing,
  unchanged by replica count.

## Decisions

### D1: One conditional-write helper replaces every lock over shared state

The store helper beside `artifacts.py` (from the dependency's D2) gains
two operations, dispatching on backend exactly as the helper already
does:

- **create-if-absent(key, bytes)** — filesystem: `O_CREAT|O_EXCL`;
  `s3://`: `PutObject` with `If-None-Match: *` (AWS S3: conditional
  writes GA Aug/Nov 2024, docs.aws.amazon.com "conditional-writes";
  returns 412 on conflict, retried by the caller).
- **update_if(key, bytes, expected_version)** — filesystem: content
  hash checked under an exclusive `flock` beside the target, then atomic
  `os.replace`; `s3://`: `PutObject` with `If-Match: <etag>` (412 on
  mismatch).

On top, a small `update(key, fn)` retry loop: read with version, apply
`fn`, conditional put; on precondition failure re-read and retry a
bounded number of times, then surface a distinct conflict error. This
one primitive replaces `approvals._lock`, the role/grant/credential
locks for shared records, and the throttle counter increment.

**Alternatives considered:** (a) a coordination service (etcd/Redis) —
rejected: new runtime dependency against the closed approved list
(AGENTS.md:102-108); (b) reuse the operator database — rejected: needs a
driver (new dependency) and app tables in a database the chart never
claims ownership of; (c) leader- or single-writer-elected decision path —
rejected: electing a leader needs a coordination primitive, so it defers
the same problem; (d) last-writer-wins with no precondition — rejected:
it silently loses a revoke or a decision, which is exactly the bug class
this change exists to remove.

**Boot probe (fail closed, mirroring the chart's `config-guard.yaml`
posture):** at startup the helper proves the configured store honors
conditional writes (put a probe key, then `If-None-Match: *` again —
an overwrite instead of 412 means unsupported) and refuses to serve with
an actionable error naming the failing operation if not. **Trade-off
accepted:** S3-compatible stores that ignore conditional headers must be
upgraded; the filesystem backend always supports them, so local/test
topologies are unaffected. This deliberately reverses the dependency's
D3 caution ("correctness would depend on backend support") — that was
acceptable while one process owned all writes, and is not acceptable
once two do.

### D2: Sessions become store records keyed by token

`create_session` writes `<root>/control-plane/sessions/<token>.json`
`{subject, method, expires}` (absolute TTL unchanged,
`OFFTAKE_SESSION_TTL`); `session_from_cookie` does a single store read
per authenticated request, treats absent-or-expired identically, and
best-effort-deletes an expired key; `destroy_session` deletes the key.
Expiry is data, so no sweeper is required — but the read path prunes as
it goes, exactly as today's opportunistic drop (`auth.py` docstring).
Throttle counters (`(client, username) -> {failures, blocked_until}`)
and OIDC auth requests (`_AUTH_REQUESTS` → store records with the
existing `AUTH_REQUEST_TTL`) move the same way; the counter increment
uses D1's `update()` retry loop.

**Alternatives:** (a) stateless signed session cookie — rejected: the
login spec's "Logout ends access — the next request is unauthenticated"
requires immediate server-side revocation, which is a store read per
request anyway, plus a denylist for the signed form; (b) LB stickiness
as the correctness mechanism — rejected: makes affinity a spec
dependency, breaks on replica failure, and cannot survive rolling
deploys; (c) per-replica counters — rejected: multiplies the login
spec's attempt limit by the replica count.

### D3: Approval decisions use D1's update loop; the lock is deleted

`decide()` becomes: read record + version, refuse if already decided
(409), set the decision, `update_if`; on 412 re-read and answer 409
`already_decided`. The dependency's D3 (record created at run creation,
gate only reads) is unchanged and unaffected. The lazy-create fallback
uses create-if-absent. `approvals._lock` is removed — no in-process lock
remains load-bearing.

**Alternative:** a cross-process lease held across the whole decision —
rejected: strictly more machinery (TTL tuning, crash recovery) for a
read-check-write that takes milliseconds, and it adds nothing the
precondition does not already give.

### D4: Audit sequence allocation is keyed by position with create-if-absent

This refines the dependency's D4 key layout (its `audit/<seq>-<id>.json`
cannot be allocated safely by two writers: both can read the same "last
seq"). New protocol, still one object per event and the same chain data:

- List the audit prefix; candidate position = max existing `seq` + 1;
  `prev_hash` = hash at that max (an event at `n+1` can only exist after
  `n`, so the predecessor is observed before it is referenced).
- `create_if_absent("audit/<candidate>.json", event)` — the key is the
  position, so at most one writer wins a position; the loser re-lists
  and retries (bounded).
- Contiguity holds because the candidate is always max+1 and the winner
  writes exactly that key; a crash after a successful put leaves a
  durable event, never a gap. Retention only removes the oldest
  positions, so allocation and `offtake audit verify` are unaffected.

**Alternatives:** (a) a separate counter document updated with D1 —
rejected: a crash between counter bump and event write creates the gap
the spec forbids; (b) per-process chain segments merged at read —
rejected: breaks "strictly increasing, no gaps" and the verify exit-code
contract as written; (c) routing appends through one elected writer —
rejected for the same reason as D1's (c). *Coordination note:* this
changes the dependency's design.md D4 key format; that change is not yet
archived, so this is surfaced here as an explicit refinement, and its
tasks/specs must be reconciled at apply time (see Risks).

### D5: Develop per-identity exclusion becomes a store lease

A same-identity request acquires
`<root>/control-plane/leases/develop/<subject>.json` via
create-if-absent — `{owner, expires_at}` with `expires_at` now + a bound
greater than the longest execution (freshness/preview 120s + margin,
develop spec's stated timeouts) — retries within the caller's existing
timeout window (504 `execution_timeout` semantics unchanged), and
deletes it on completion; an expired lease is stealable, so a crashed
holder blocks its identity for at most one lease TTL. The process-local
`BoundedSemaphore` (`develop.py:159`) stays for what it actually is —
per-process capacity. The per-process `_LOCKS` dict is removed; the lease
is the single path on both backends (one convention, dependency D2's
argument).

**Alternative:** keep the in-process lock and rely on LB affinity for
same-user routing — rejected, same as D2(b); per-replica slots without a
lease — rejected: two replicas would run one identity's dbt against one
workspace simultaneously, the exact single-writer failure the develop
spec scenario pins.

### D6: Role, grant, and credential mutations ride the same update loop

`rbac.set_role`/`revoke_role`, `grants.put`/`revoke`, and
`CredentialStore.issue`/`revoke`/`rotate` keep their checks
(`LastAdminConflict`, idempotent revoke) but perform them inside D1's
read-conditional-write loop instead of a process lock, so a concurrent
revoke cannot be overwritten by a stale writer. `CredentialStore.validate`
keeps its best-effort `last_used_at` write, now conditional — a
precondition failure drops only that bookkeeping write (log, never
raise), so it can never clobber a concurrent revoke. Reads stay fresh
per request per the dependency's D6 (no cache).

### D7: What stays process-local, deliberately

Discovery/JWKS and lineage-parse caches (pure caches, rebuildable), the
audit retention sweep and its `_SWEEP_LOCK` (idempotent deletes against
shared keys; N sweepers only duplicate work, never corrupt), the
develop capacity semaphore, session-cookie parsing, and `reset_bounds()`
as the test seam. Nothing in this list is load-bearing for correctness.

## Risks / Trade-offs

- [An operator's S3-compatible store silently ignores conditional
  headers] → the D1 boot probe refuses to start with an error naming the
  unsupported operation; upgrading the store is the path (recorded
  trade-off in D1).
- [A write path missed in the inventory still mutates shared records
  unconditionally] → the apply phase includes a sweep of every write
  site listed in proposal.md's Impact; any new one must use `update()`.
- [The dependency's audit key format (`<seq>-<id>`) conflicts with D4]
  → surfaced openly here; the apply order is dependency-first, and this
  change's tasks reconcile D4's key layout before audit work starts.
- [Per-request store reads (session, role, credential) add latency] →
  same class and magnitude as the dependency's accepted per-request
  reads (its D6); measured before any cache, never cached by default.
- [Lease TTL vs. long executions: a holder outlives its lease] → TTL is
  derived from the spec's own execution bounds (120s max + margin), and
  executions cannot exceed those bounds by design.
- [Audit allocation retry loop under burst] → audit is a low-volume
  admin trail (the dependency's D4 premise); retries only occur when two
  appends collide in the same instant.
- [Upgrade ends every live session] → identical to today's behavior:
  sessions are in-memory and die on every restart already (`_SESSIONS`,
  `auth.py:41`); no regression, recorded in the migration plan.

## Migration Plan

1. Land `add-durable-control-plane-state` first (declared dependency).
2. Deploy; the boot probe verifies conditional-write support. Sessions,
   throttle counters, and pending registrations start empty — as they
   already do on any restart; roles/credentials/grants/audit come from
   the store via the dependency's boot migration, then switch to the
   conditional update path on first write.
3. Verify single-replica parity: sign in, throttle a login, complete an
   OIDC round trip, device login, approve/reject, run a preview, revoke a
   credential — all behave as before.
4. Rollback: revert the commit. Store keys written by the new code
   (`sessions/`, `leases/`, `audit/<n>` positions) are ignored by the old
   code, which returns to process-local memory and its old audit key
   layout; no schema is destroyed.

## Open Questions

None — the phase boundary is recorded in proposal.md (phase 2 is a
separate change), the conditional-write backend requirement is decided
in D1 with its trade-off stated, and the dependency's D4 key-layout
conflict is resolved here in D4 rather than deferred.
