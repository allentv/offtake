# Kubernetes installation (production path)

Offtake has two deployment paths:

- **docker compose** — the 5-minute MVP path on a single host
  ([README](https://github.com/allentv/offtake/blob/main/README.md), [architecture](architecture.md)).
- **Helm chart (`charts/offtake/`)** — the production path: one stateless
  `helm install` pointed at services you run and back up, a single
  entrypoint with optional Ingress/TLS, credentials only as secrets, and no
  PersistentVolumeClaims anywhere in the chart.

This document is the chart's manual: prerequisites, install/upgrade/uninstall,
the values ↔ compose mapping, the runner invocation, scaling, and the
persistence boundary. Scope decisions live in
[MVP-SCOPE.md](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md) (D4 and the deferred bundle); component
detail lives in [architecture.md](architecture.md).

## Tooling

| Tool | Why | Notes |
|---|---|---|
| `helm` ≥ 3.16 | lint/template/install the chart | opt-in contributor tool — **not** part of `mise run check` |
| `kubectl` | cluster access, fixtures, runner Jobs | |
| Docker (plus `pnpm` for the SPA) | build the two chart images | `pnpm build` in `web/` first |
| a cluster | kind or minikube for local smoke; any conformant cluster for production | single node is enough (no shared volumes) |

Optional locally: [`kubeconform`](https://github.com/yannh/kubeconform) for
the render check CI runs (`.woodpecker.yml`, step `chart`):

```bash
helm lint charts/offtake
helm lint charts/offtake -f charts/offtake/ci/fixture-values.yaml
helm template charts/offtake > /tmp/default.yaml
helm template charts/offtake -f charts/offtake/ci/fixture-values.yaml > /tmp/fixture.yaml
diff <(helm template charts/offtake -f charts/offtake/ci/fixture-values.yaml) /tmp/fixture.yaml
diff dags/offtake_jobs.py charts/offtake/files/dags/offtake_jobs.py   # chart copies its DAG source
kubeconform -strict -summary /tmp/default.yaml /tmp/fixture.yaml
sh charts/offtake/ci/render-assert.sh   # HA assertions: replicas 2, PDB at >= 2, drain window
```

## Production prerequisites

The chart provisions **no state**. Three services must exist before
`helm install`; each is entirely yours to run, back up, and upgrade.

1. **Object store (S3 API)** — artifact state (D7 layout), run snapshots,
   lineage/freshness/catalog, CI records, and control-plane operational
   state (roles, device grants, credentials, audit, approvals — the
   `control-plane/` keys, [architecture.md](architecture.md)). Any
   implementation works: MinIO, RustFS, Garage, cloud buckets. Create the
   bucket first (the compose stack does this with `offtake artifacts
   ensure`; the local fixtures run the same command as a Job).
2. **Metadata database (Postgres)** — Airflow's history: DAGs, DAG runs,
   task instances. `CREATE DATABASE …` before install; the chart connects
   only.
3. **Warehouse** — where dbt builds. DuckDB (default) runs as a pod-local
   file under scratch; `warehouse.type` also accepts `postgres`, `redshift`,
   `bigquery`, and `snowflake` (`warehouse.db.*` carries their connection
   values, see
   [warehouse-config](https://github.com/allentv/offtake/blob/main/openspec/specs/warehouse-config/spec.md)).
   For production, a server warehouse is the point: the file target dies
   with the pod. BigQuery's key file mounts from `warehouse.keyfileSecret`
   (below).

### Connection values and secrets

Required at install (the install fails naming anything missing —
`templates/config-guard.yaml`):

| Group | Inline values | Or point at an existing secret |
|---|---|---|
| Object store endpoint/root | `s3.endpoint`, `s3.artifactsRoot` (`s3://…` only) | — |
| Object store credentials | `s3.accessKeyId`, `s3.secretAccessKey` | `s3.existingSecret` + `s3.accessKeyKey` / `s3.secretKeyKey` |
| Metadata DB | `airflow.database.host/name/user/password` | `airflow.database.existingSecret` + `passwordKey` |
| Airflow API user | `airflow.api.password` | `airflow.api.existingSecret` + `passwordKey` |
| Warehouse (postgres, redshift, snowflake) | `warehouse.db.host/name/user/password` | `warehouse.existingSecret` + `passwordKey` |
| BigQuery keyfile | `warehouse.keyfileSecret` + `warehouse.keyfileKey` — mounted at `warehouse.keyfilePath`, which is the `OFFTAKE_DB_KEYFILE` value (runner Job) | a Secret whose key holds the GCP service-account JSON |

Inline credentials render into one chart-managed Secret
(`<release>-credentials`) and reach workloads only as `secretKeyRef` —
**the chart ships no credential defaults**, and rendered manifests contain
no literal password or access key. Prefer `existingSecret` in production:

```yaml
# my-values.yaml
s3:
  endpoint: https://minio.internal:9000
  artifactsRoot: s3://offtake-artifacts
  existingSecret: offtake-s3        # keys: access-key-id, secret-access-key
airflow:
  database:
    host: pg.internal
    name: offtake_airflow
    user: offtake
    existingSecret: offtake-metadata-db   # key: password
  api:
    existingSecret: offtake-airflow-api   # key: airflow-api-password
warehouse:
  type: postgres
  db:
    host: pg.internal
    name: offtake
    user: offtake
    existingSecret: offtake-warehouse-db  # key: password
```

## Images

The chart references two images built from this repo (override with
`image.proxy.*` / `image.app.*`):

```bash
pnpm --dir web build                    # web/dist must exist first
docker build -f Dockerfile.proxy -t offtake/proxy:0.1.0 .
docker compose build airflow            # base: airflow + dbt-oss + offtake CLI
docker build -f Dockerfile.app -t offtake/airflow-app:0.1.0 .
```

`Dockerfile.app` chains the compose-built airflow image and bakes the dbt
project at `/workspace/project` — one image serves the webserver, scheduler,
ui-api and the runner Job (design D4). Your own project: build an equivalent
image and set `image.app.repository/tag`. Push both to your registry for
multi-node clusters; on a single node, `kind load docker-image …` works.

`Dockerfile.proxy` packages the Caddyfile, the built SPA and `volumes/docs`.
Docs are baked at **build** time: run `offtake docs build` and rebuild the
proxy image to publish generated docs (compose bind-mounts them live; the
image trade-off is deliberate — design D3).

## Install

```bash
kubectl create namespace offtake
helm install offtake charts/offtake -n offtake -f my-values.yaml
kubectl -n offtake rollout status deploy/offtake-webserver
kubectl -n offtake rollout status deploy/offtake-scheduler
```

Missing required configuration fails before anything is created, naming the
value:

```text
Error: INSTALLATION FAILED: … s3.endpoint is missing — the object-store S3
endpoint (values: s3.endpoint, e.g. http://minio.storage.svc:9000)
```

(The guard runs `lookup` against the live cluster — offline `helm lint` /
`helm template` render without credentials by design, which is what lets CI
lint the chart with default values.)

### Single entrypoint

Everything reaches one Service — the proxy:

```bash
kubectl -n offtake port-forward svc/offtake-proxy 8080:80
# http://localhost:8080            control-plane UI
# http://localhost:8080/api/health  API
# http://localhost:8080/docs/       dbt docs site (baked into the image)
# http://localhost:8080/airflow/    Airflow UI
```

`service.type: NodePort` / `LoadBalancer` also work (`proxy.service.*`).

### Ingress and TLS

```yaml
ingress:
  enabled: true
  className: nginx
  annotations: {}
  hosts:
    - host: offtake.example.com
      paths:
        - /
  tls:
    - secretName: offtake-tls        # your certificate — the chart issues none
      hosts:
        - offtake.example.com
```

The Ingress routes the host to the proxy Service; `airflow.baseUrl`
(`AIRFLOW__WEBSERVER__BASE_URL`) derives from the first host — `https://`
when `tls` is set, `http://` otherwise — so Airflow's redirects and links
match the edge. Set `airflow.baseUrl` explicitly to override (the local
fixture values pin `http://localhost:8080/airflow` for port-forward testing).

## values ↔ compose env mapping

Every knob `docker-compose.yml` exposes maps to a value; credentials gained
the secret treatment above. Compose-only services map to prerequisites
instead: `airflow-db` → `airflow.database.*`, `rustfs` → `s3.*`,
`rustfs-init` → run `offtake artifacts ensure` before install.

| compose env (service) | chart value | chart default |
|---|---|---|
| `AIRFLOW__CORE__EXECUTOR` (airflow) | `airflow.executor` | `LocalExecutor` |
| `AIRFLOW__CORE__LOAD_EXAMPLES` (airflow) | `airflow.loadExamples` | `"false"` |
| `AIRFLOW__DATABASE__SQL_ALCHEMY_CONN` (airflow) | `airflow.database.*` — assembled at start from pieces + the secret password, never a manifest literal | required |
| `AIRFLOW__WEBSERVER__BASE_URL` (airflow) | `airflow.baseUrl` | derived: ingress host, else `http://localhost:8080/airflow` |
| `AIRFLOW__API__AUTH_BACKENDS` (airflow) | `airflow.api.authBackends` | compose default |
| `AIRFLOW_BASE_URL` (airflow, ui-api) | `airflow.internalBaseUrl` (server-to-server API client) | `http://airflow:8080/airflow` |
| `OFFTAKE_AIRFLOW_API_PASSWORD` (airflow, ui-api) | `airflow.api.password` / `airflow.api.existingSecret` | required (no shipped default) |
| `OFFTAKE_JOB_RETRIES` (airflow, ui-api) | `airflow.jobRetries` | `"1"` |
| `OFFTAKE_APPLY_POOL_SLOTS` (airflow) | `airflow.applyPoolSlots` | `"1"` |
| `OFFTAKE_ARTIFACTS_ROOT` (airflow, runner, ui-api) | `s3.artifactsRoot` | required, `s3://…` only |
| `AWS_ENDPOINT_URL` (airflow, runner, ui-api) | `s3.endpoint` | required |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | `s3.accessKeyId` / `s3.secretAccessKey` (or `s3.existingSecret`) | required |
| `OFFTAKE_DUCKDB_PATH` (airflow, runner) | `warehouse.duckdbPath` | `/workspace/warehouse/offtake.duckdb` |
| `OFFTAKE_WAREHOUSE_TYPE`, `OFFTAKE_DB_*` | `warehouse.type`, `warehouse.db.*` — reaches dbt-executing workloads (webserver, scheduler, runner) | `""` (= duckdb) |
| `OFFTAKE_DB_KEYFILE` (runner) | `warehouse.keyfileSecret` / `warehouse.keyfileKey` / `warehouse.keyfilePath` — Secret mounted into the runner Job, env set to the mounted path | `""` |
| `OFFTAKE_SLACK_WEBHOOK_URL` (airflow, ui-api) | `alerts.slackWebhookUrl` / `alerts.existingSecret` | `""` |
| `OFFTAKE_ALERT_EMAIL` (airflow, ui-api) | `alerts.alertEmail` | `""` |
| `AIRFLOW__SMTP__SMTP_HOST/PORT/USER/PASSWORD/MAIL_FROM` | `smtp.*` | `""` |
| `AIRFLOW__SMTP__SMTP_STARTTLS` (ui-api) | `smtp.starttls` | `"true"` |
| `OFFTAKE_AUTH_USERS` (ui-api) | `uiApi.auth.users` / `uiApi.auth.existingSecret` | `""` — **no shipped default**; configure users or OIDC before sign-in |
| `OFFTAKE_BOOTSTRAP_ADMINS` (ui-api) | `uiApi.bootstrapAdmins` | `offtake` |
| `OFFTAKE_USERS_FILE` / `OFFTAKE_SESSION_TTL` (ui-api) | `uiApi.usersFile` / `uiApi.sessionTtl` | `""` / `"86400"` |
| `OFFTAKE_OIDC_ISSUER/CLIENT_ID/CLIENT_SECRET/SCOPES/REDIRECT_URI` (ui-api) | `oidc.*` (secret via `oidc.existingSecret`) | `""` (method not configured) |
| `OFFTAKE_ROLES_FILE` / `OFFTAKE_DEVICES_FILE` (ui-api, optional overrides) | `uiApi.rolesFile` / `uiApi.devicesFile` | `""` — derived from `s3.artifactsRoot` (`control-plane/roles.json`, `devices.json`); set only for an explicit filesystem path or `s3://` URI |
| `OFFTAKE_CREDENTIALS_FILE` (ui-api, optional override) | `uiApi.credentialsFile` | `""` — derived: `control-plane/credentials.json` |
| `OFFTAKE_AUDIT_DB` / `OFFTAKE_AUDIT_RETENTION_DAYS` (ui-api) | `uiApi.auditDb` / `uiApi.auditRetentionDays` | `""` / `""` — audit trail derived: `control-plane/audit/`; unset retention keeps events indefinitely |
| `OFFTAKE_DBT_VERSION` (ui-api) | `uiApi.dbtVersion` | `2.0.15` (the image's dbt-oss) |
| `OFFTAKE_PROFILES_DIR` / `OFFTAKE_CI_WORKSPACE_ROOT` (runner) | fixed — image/mount layout, not a knob | `/workspace/project`, `/workspace/ci-workspaces` |

Structural, by design: Service names `airflow` and `ui-api` (the shared
Caddyfile reverse-proxies exactly those hostnames), the `/airflow` path
prefix, and the paths above.

## Runner invocation (on-demand dbt jobs)

Jobs are immutable, so the runner is **render-then-create** — one Job per
invocation, absent from the release entirely unless `runner.enabled=true`:

```bash
helm template offtake charts/offtake -f my-values.yaml \
  --set runner.enabled=true \
  --set runner.args="ci run --project /workspace/project --pr 42 --skip-lint && offtake artifacts push --env dev" \
  --show-only templates/runner-job.yaml \
  | kubectl -n offtake create -f -
```

- The release name keeps the Job's Secret references pointed at the release;
  `--show-only` renders just the Job instead of re-creating the stack.
- The Job runs the same image and environment contract as everything else —
  object store and warehouse included — so artifacts land under
  `<s3.artifactsRoot>/…` in the D7 layout and terminate when dbt does
  (`runner.backoffLimit: 0`: a failed build is a failed Job, not a retry
  loop).
- `--skip-lint` because `dbt lint` needs the full dbt distribution
  ([ci.md](ci.md)); everything else in `ci run` runs as specified.
- Watch it: `kubectl -n offtake get jobs -w`, logs from the Job's pod.

## Scaling and limits

- **Stateless, horizontally scalable**: `proxy.replicaCount`,
  `airflow.webserver.replicaCount`, `uiApi.replicaCount`, each with optional
  soft pod anti-affinity (`*.antiAffinity: true` — spread when the cluster
  can, never block scheduling). All state lives outside the pods.
- **Control plane defaults to the HA minimum — two replicas**:
  `uiApi.replicaCount` ships `2`. Correctness holds at any replica count
  ≥ 1 (the shared-state store makes single-replica installs fully
  supported: `--set uiApi.replicaCount=1`, documented as **not** highly
  available), while *high availability* means N ≥ 2 — only then can one
  replica be disrupted or rolled while another serves. `sh
  charts/offtake/ci/render-assert.sh` asserts the default (and fails if
  it regresses).
- **PodDisruptionBudget (ui-api only)**: at ≥ 2 replicas the chart
  renders a `PodDisruptionBudget` with `minAvailable: 1`, so a voluntary
  disruption — node drain, cluster upgrade, eviction — can never take
  the control plane to zero ready endpoints. At one replica (or with
  `--set uiApi.pdb=false`) no budget renders: a lone replica claims no
  HA and must never block cluster maintenance. Component budgets for the
  proxy and Airflow, and HPA, remain recorded deferrals (MVP-SCOPE).
- **Drain contract**: on SIGTERM a replica stops accepting new
  requests, completes the requests already in flight — including their
  synchronous audit appends — and exits within
  `uiApi.terminationGracePeriodSeconds` (default **30 s**) while the
  remaining replica keeps serving through the single entrypoint. A
  develop execution outliving that window is not waited out: it
  recovers through the cross-process identity lease (TTL-bound,
  stealable once expired), so no workspace is ever driven by two
  replicas concurrently.
- **Scheduler is a singleton, not a value**: LocalExecutor executes tasks
  inside the scheduler process, so a second scheduler would double-execute
  work (design D2/D9). Scale via `airflow.scheduler.resources`.
- **LocalExecutor ceiling**: task parallelism is bounded by the scheduler
  pod's CPU/memory. That is an honest production topology at this product's
  scale; KubernetesExecutor ("remote execution"), scheduler HA and HPA
  are recorded deferrals (MVP-SCOPE), not hidden ones — the snapshot
  pipeline's log collection depends on
  scheduler-local logs, which is the main reason they are not a value flip.
- Every component ships non-zero default `resources`; override per
  component.

## Persistence and backup boundary

**The chart owns no volumes** — no PersistentVolumeClaim is rendered, only
pod-local `emptyDir` scratch. Restarting or rescheduling control-plane pods
loses none of: run history, run snapshots, lineage, freshness, catalog, D7
environment state, or operational state — role assignments, device grants,
machine credentials, audit events, and approval records all serve from
your object store, and Airflow history from your metadata database.
**Those three services are yours to back up**; `helm uninstall` never
touches them. Coordination needs no shared volume either: the API and the
scheduler's approval gate read the same `approvals/<run_id>.json` key off
the store root, so a decision made in one process is observed by the
other.

Pod-local scratch that is *not* yours to back up (lost with the pod):

| Scratch | Contents |
|---|---|
| `/opt/airflow/logs` (webserver, scheduler) | task log files; snapshots copy step logs into the object store at finalize |
| `/workspace/warehouse` | DuckDB file when `warehouse.type` is empty (use postgres for durable builds) |
| `/workspace/ci-workspaces` | per-run unpacked project sources (rebuildable) |
| `/var/run/secrets/offtake/warehouse` | BigQuery service-account JSON when `warehouse.keyfileSecret` is set (runner Job; `warehouse.keyfilePath` names the file) |

## Local smoke test (fixtures)

The fixtures are plain manifests outside the chart — Postgres serving both
the metadata DB and the `offtake` warehouse database, plus RustFS and a
bucket-ensure Job (`deploy/fixtures/`). Volumes in fixtures are fine: the
zero-PVC rule binds the chart, not the lab.

```bash
kind create cluster --name offtake                 # or minikube
kubectl apply -f deploy/fixtures/
kubectl -n offtake-fixtures wait --for=condition=complete job/object-store-ensure --timeout=180s

docker build -f Dockerfile.proxy -t offtake/proxy:0.1.0 .
docker compose build airflow && docker build -f Dockerfile.app -t offtake/airflow-app:0.1.0 .
kind load docker-image offtake/proxy:0.1.0 offtake/airflow-app:0.1.0 --name offtake

helm install offtake charts/offtake -n offtake --create-namespace \
  -f charts/offtake/ci/fixture-values.yaml
kubectl -n offtake rollout status deploy/offtake-webserver
kubectl -n offtake port-forward svc/offtake-proxy 8080:80 &
curl http://localhost:8080/api/health               # {"status": "ok"}
curl http://localhost:8080/airflow/health           # metadatabase + scheduler healthy
```

The same fixture values file is what CI lints and renders
(`charts/offtake/ci/fixture-values.yaml`).

## Two-replica acceptance (kind)

The HA contract — two replicas serving one state store, the dependency
readiness gate, the drain contract, the disruption budget — is proven
end-to-end by `deploy/ha-acceptance.sh` against a disposable cluster.
Prerequisites are the smoke test's: the two images built (the proxy
image needs `web/dist` first), `kind`, `kubectl`, `helm`, `docker`,
`curl`, and `jq` on PATH, everything run from the repository root:

```bash
cd web && pnpm build && cd ..    # Dockerfile.proxy copies web/dist
docker build -f Dockerfile.proxy -t offtake/proxy:0.1.0 .
docker compose build airflow && docker build -f Dockerfile.app -t offtake/airflow-app:0.1.0 .

./deploy/ha-acceptance.sh
```

The run asserts, in order: the render assertions; two Ready ui-api pods
with the PDB present; the unauthenticated readiness contract (200 with
a status-only body when healthy, 503 when the object store stops while
liveness keeps the pod alive, recovery after the store returns);
cross-replica state sharing (a session established against replica A
authorizes against B, an approval decided through A is read through B,
audit events appended on both replicas pass `offtake audit verify`); the
drain contract (a compile in flight when SIGTERM lands completes and
its audit event is durable before the replacement pod is Ready, while
the surviving replica serves every request throughout); and the
disruption budget (one eviction allowed at two replicas, the second
eviction and `kubectl drain` blocked, both released after scaling to
one replica — where no budget renders).

The cluster is torn down on exit; keep it for inspection with
`HA_KEEP=1 ./deploy/ha-acceptance.sh`. CI runs the same script as the
manual/scheduled `ha-acceptance` job (`.woodpecker.yml`), while the
render assertions run on every chart change.

## Upgrade and uninstall

```bash
helm upgrade offtake charts/offtake -n offtake -f my-values.yaml
```

A changed value rolls only the workloads that consume it (the DAG copy
carries a checksum annotation, so changed DAGs roll the airflow pods too —
`subPath` mounts do not update live). Credentials in a rendered Secret
update in place; existing pods keep the old env until they roll.

```bash
helm uninstall offtake -n offtake
```

Removes the release's resources only: fixtures, your object store, database
and warehouse — and their data — are untouched by both operations.
