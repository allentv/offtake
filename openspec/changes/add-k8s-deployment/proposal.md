# Proposal

## Why

Docker compose is the MVP path (MVP-SCOPE D4); the Helm chart is the
**production deployment path** and must be designed as such, not as
compose translated to YAML. A production Offtake runs on a cluster an
operator already trusts: state lives in services they run and back up
(Postgres for Airflow metadata, an S3-compatible object store for
artifacts and snapshots, a server warehouse for dbt), the control plane
deploys declaratively with TLS at the edge, credentials come from
secrets with no shipped defaults, and components carry resource
requests, probes, and sane restart behavior. MVP-SCOPE:52 defers "k8s/
Helm packaging, HA, remote execution, autoscaling" as one line; this
change delivers the packaging production-grade and records the rest as
explicitly sequenced follow-ups rather than silently omitting them.

## What Changes

- **A Helm chart** (`charts/offtake/`) deploying the control plane as a
  **stateless deployment**: proxy (Caddy), Airflow webserver +
  scheduler, control-plane API, and the dbt runner as an on-demand job.
  One `helm install` — pointed at operator-provided object store,
  database, and warehouse connections — yields a single entrypoint URL
  (Service, plus an optional values-driven Ingress with TLS).
- **Zero PersistentVolumeClaims.** The chart renders no volumes for
  state; pod-local scratch `emptyDir`s only. Run state and snapshots
  resolve through the object store, Airflow history through the
  configured database, and dbt builds against the operator's warehouse
  via the environment contract (`OFFTAKE_WAREHOUSE_TYPE` /
  `OFFTAKE_DB_*`).
- **Production values surface**: required external-service connections
  (missing config fails install with an actionable message),
  credentials only as Secret references with **no shipped defaults**
  (compose's default-credential pattern deliberately does not carry
  over), per-component replica counts and resource requests/limits,
  Ingress class/hosts/TLS, and the `OFFTAKE_*` / `AIRFLOW_*` env knobs
  compose exposes.
- **Runtime model**: single scheduler (documented), horizontally
  scalable stateless components (webserver, ui-api), LocalExecutor
  retained — KubernetesExecutor/"remote execution" recorded as a
  separate future capability with its reasons (task-log pipeline,
  RBAC surface).
- **Verification**: CI renders-lint-schema gate (mirrors the existing
  `compose-config`/`caddy-validate` steps), plus a documented
  production-shaped smoke on a single-node local cluster: external
  fixtures, install, a real dbt build against a Postgres fixture
  landing artifacts in the fixture object store, upgrade, uninstall.
- **Docs**: production installation path beside compose; MVP-SCOPE
  D4/out-of-scope lines updated in the same change (AGENTS.md docs
  rule).

### Capabilities

#### New Capabilities

- `k8s-deployment`: declarative, volume-free production packaging of
  the Offtake control plane for Kubernetes via Helm —
  install/upgrade/uninstall lifecycle, values-based configuration of
  external state services, edge exposure with TLS, and a
  single-entrypoint acceptance on a conformant cluster.

#### Modified Capabilities

- none. No existing spec's requirements change: the chart is an
  additional packaging of already-specified behavior (compose remains
  the MVP path).

### Impact

- **New**: `charts/offtake/` (chart, values, templates incl. optional
  Ingress); `Dockerfile.proxy` (Caddyfile + built SPA + docs);
  `docs/kubernetes.md` (production install); out-of-band smoke-test
  fixtures.
- **Changed**: `.woodpecker.yml` (helm lint + template validation),
  `MVP-SCOPE.md` (D4 packaging note; line 52's deferred bundle now
  splits — packaging delivered, HA/remote-execution/autoscaling still
  future), `docs/architecture.md` packaging note.
- **Unchanged by this change**: `src/offtake/`, `docker-compose.yml`.
- **Prerequisites (both must apply first)**:
  1. `add-object-store-snapshots` — control-plane state resolves
     through the object store, so the chart needs no shared mount.
  2. `add-postgres-warehouse` — the env contract and adapter that let
     dbt builds target the operator's server warehouse.
- **Tooling impact**: `helm` + a local cluster (minikube or kind) are
  opt-in contributor tools, never part of `mise run check`. The object
  store server image (RustFS, rusts3, Garage, or a managed bucket) is
  a fixture/values choice — the chart only speaks S3 API.
