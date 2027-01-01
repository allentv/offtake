# Design

## Context

Compose defines the component graph: Caddy proxy on :8080 (single
entrypoint: built SPA + docs + `/api/*` + `/airflow`), Airflow
webserver+scheduler in one container (LocalExecutor, idempotent
migrate + fixed API user bootstrap in the start command), Postgres
metadata DB, `ui-api`, RustFS, runner profile. Everything configurable
flows through env vars — no `src/offtake/` changes are needed here.
Storage model (decided): the control plane is **stateless** — Airflow
gets a database connection URL only (standard practice), object-store
state (D7 keys + `runs/` snapshots) resolves via
`OFFTAKE_ARTIFACTS_ROOT`, and dbt targets the operator's warehouse
through the env contract landed by `add-postgres-warehouse`. Compose
runs `user: 0:0` on airflow *only* to fix bind-mount ownership (its own
comment) — with no mounts, the image default uid applies. Prerequisites:
`add-object-store-snapshots` + `add-postgres-warehouse`. Tooling here:
`kubectl` only.

## Goals / Non-Goals

**Goals:**

- Production posture: no chart-owned state, no shipped credentials,
  resource requests/limits, probes, restart-safety, optional Ingress +
  TLS, scalable stateless components.
- Parity of the *component graph* with compose (same containers,
  same env contract) — not parity of its demo shortcuts.
- Mechanical validation in CI every change; a production-shaped smoke:
  external fixtures → install → real dbt build → upgrade → uninstall.

**Non-Goals:**

- Provisioning the operator's object store, metadata database, or
  warehouse — the chart only connects (fixtures for the smoke test live
  out-of-band).
- HA control planes: scheduler HA, multi-replica coordination,
  PodDisruptionBudgets; autoscaling/HPA; remote execution
  (KubernetesExecutor) — sequenced explicitly below (D9), matching
  MVP-SCOPE:52's remaining deferrals.
- Observability stack (metrics/ServiceMonitor, log shipping beyond the
  snapshot store), backup automation (external services are the
  operator's to back up — documented), certificate issuance (Ingress
  consumes an operator-provided TLS secret or annotations).
- Replacing compose; choosing the S3 server product; additional
  warehouse adapters.

## Decisions

**D1 — Stateless chart: control plane + two external connections + one
warehouse contract.** Templates for proxy, airflow
(webserver+scheduler, compose bootstrap command preserved), ui-api, and
the runner Job. Values supply `s3.*` and `airflow.database.*` (required
— `required` enforcement fails install naming the gap) and pass
`OFFTAKE_WAREHOUSE_TYPE`/`OFFTAKE_DB_*` through to dbt-executing
workloads. No Postgres, no object store, no warehouse in the chart.

**D2 — Workloads: one singleton, the rest scalable.** Deployments +
Services + readiness probes (migrate-in-command makes rollouts
idempotent — the compose comment already asserts re-run tolerance).
`airflow.scheduler.replicaCount` fixed at 1 with the reason in a
comment (LocalExecutor execution happens in the scheduler; scheduler HA
is a future capability). `webserver` and `ui-api` carry
`replicaCount` values with optional soft pod anti-affinity — both are
stateless over their external stores. Per-component
`resources` requests/limits values with non-zero defaults (production:
no unbounded pods). Scratch `emptyDir`s only (Airflow logs/tmp, dbt
`target/`); no PVC templates exist. Security: run as the image default
uid (airflow image's 50000 — root was a bind-mount workaround, not a
requirement) with `fsGroup` on scratch; the runner image is root-based
today — its Job runs under a values-settable securityContext, verified
against the image at apply time.

**D3 — Proxy gets a small derived image** (`Dockerfile.proxy`,
`FROM caddy:2-alpine`, COPY Caddyfile + `web/dist` + `volumes/docs`).
ConfigMap content rejected: `web/dist` (488K) crowds the 1MiB limit.
Compose keeps its bind mounts; both paths consume the same repo files.

**D4 — Runtime content: `dags/` as ConfigMap; sample project baked into
a chart app image** (default `project.image`, values-overridable to a
user image; 15M won't fit ConfigMaps). Warehouse: nothing to mount —
dbt connects out to the operator's database per the prerequisite's env
contract; the smoke test's fixture Postgres serves both the metadata
DB and a warehouse database.

**D5 — Credentials: values → Secrets, zero defaults.** `existingSecret`
preferred, inline values otherwise (→ Secret at render). The compose
default-credential pattern (`offtake`/`offtake-secret`) deliberately
does NOT carry over: production installs must bring secrets, and the
spec's missing-config failure is the guardrail. Determinism holds for
any identical values file — no generation machinery needed (external
services own their credentials; the chart relays, never mints).

**D6 — Runner: render-then-create one-shot Job** — absent by default;
`helm template … --set runner.enabled=true --set runner.args=… |
kubectl create -f -` (Jobs are immutable; `kubectl run` reintroduces
hand-written scaffolding).

**D7 — Verification: two tiers, production-shaped cluster tier.**
Tier 1 (CI, no cluster): `helm lint`, `helm template` (defaults +
fixture values), double-render determinism diff, `kubeconform` — the
`caddy-validate`/`compose-config` pattern; out of `mise run check`
(helm is not a dev-venv tool). Tier 2 (single-node minikube/kind):
out-of-band fixtures first (Postgres pod — metadata DB *and*
warehouse DB — plus an S3-compatible server pod; plain manifests, MAY
use volumes: the zero-PVC rule binds the chart, not the lab), then
install → rollout → entrypoint serves UI/API/Airflow → runner Job
performs a real dbt build against the Postgres fixture with artifacts
landing in the S3 fixture under the D7 layout → upgrade rolls a
changed value → uninstall removes chart resources, fixtures and their
data untouched. Why still single-node: with no shared volumes there is
no cross-node constraint to exercise, and single replicas schedule
anywhere; `kind` (3-node config) or `minikube --nodes 3` fabricates
multi-node in minutes should HA work ever need it.

**D8 — Edge: proxy Service is the entrypoint; Ingress is optional and
values-driven.** `service.type` (ClusterIP default; port-forward for
local, NodePort/LoadBalancer otherwise) plus an `ingress` values block
(enabled, className, hosts, annotations, `tls` referencing an
operator-provided secret) rendering a standard Ingress to the proxy.
`AIRFLOW__WEBSERVER__BASE_URL` derives from the configured host —
already env-plumbed.

**D9 — Executor: LocalExecutor now; KubernetesExecutor is its own
future capability.** Rationale recorded, not assumed: the snapshot
finalization task copies step logs from the scheduler-local log
directory (`AIRFLOW__LOGGING__BASE_LOG_FOLDER`) — KubernetesExecutor
moves task logs into per-task pods and forces remote-logging plumbing
plus RBAC/service-account/pod-template surface. That is MVP-SCOPE:52's
"remote execution" line — a different change with different risks,
planned rather than smuggled in. LocalExecutor on a resource-bounded
scheduler pod is a legitimate production topology at this product's
scale; scaling today = raising the scheduler's resources value.

**D10 — Prerequisite ordering:** `add-object-store-snapshots` and `add-postgres-warehouse` apply first; this change edits no
compose and no images beyond `Dockerfile.proxy` — with two exceptions the
smoke test forced, both pre-existing product bugs this spec's acceptance runs
through, fixed at the root rather than masked:

1. `airflow/Dockerfile` pins `pyopenssl>=25`: fastmcp's `joserfc` forces
   `cryptography>=45`, and the base image's pyOpenSSL 24.3.0 breaks every
   `botocore` import beside it (`_lib.GEN_EMAIL`) — so compose's object-store
   paths crashed identically. Cryptography cannot move down (`<44` conflicts
   with joserfc), so pyOpenSSL moves up.
2. `webapi/reads.py` `_find_catalog` gains the empty-prefix guard every other
   key join already had: a bare `s3://bucket` root (the documented
   compose/chart shape) listed `/project/` and matched nothing, so the
   catalog endpoint could never serve a persisted catalog. Regression test in
   `tests/test_webapi_catalog.py`.

## Risks / Trade-offs

- [Cold start: three external endpoints before install] → documented
  fixture setup for local (one `kubectl apply` each), managed services
  in production; the missing-config failure names the gap.
- [LocalExecutor ceiling on scheduler pod resources] → honest in docs;
  D9 records the migration path instead of pretending parity with
  large-scale Airflow.
- [Chart drifts from compose] → values ↔ compose env mapping table in
  docs + tier-1 render gate; both views stay thin over one env contract.
- [Fixture/chart divergence] → fixtures are plain pods providing only
  endpoints the values point at.
- [Sample project on Postgres in the smoke] → models verified
  dialect-neutral; any build failure there is product work surfaced by
  the test, not masked.
- [MVP-SCOPE says compose-only / k8s deferred] → same-change doc
  updates; compose remains the 5-minute MVP path, the chart is the
  production path — both stated plainly.

## Migration Plan

Additive packaging; compose and `src/offtake/` untouched here.
Prerequisites land first, chart second. Rollback = `helm uninstall`
(external data untouched by design) or revert.

## Open Questions

None.
