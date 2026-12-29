# Tasks

> **Prerequisites (both must be applied first):**
> `add-object-store-snapshots` (state resolves through the object
> store) and `add-postgres-warehouse` (warehouse env contract +
> adapter) — the smoke test builds against a Postgres fixture.

## 1. Chart foundation and proxy image

- [ ] 1.1 Scaffold `charts/offtake/` (`Chart.yaml`, `values.yaml`,
  `_helpers.tpl`) and add `Dockerfile.proxy` packaging Caddyfile +
  `web/dist` + `volumes/docs` (compose bind mounts untouched). Values:
  required `s3.*` + `airflow.database.*` (via `required` — no
  defaults), `warehouse.*` passthrough (`OFFTAKE_WAREHOUSE_TYPE`,
  `OFFTAKE_DB_*`), `existingSecret`-first credentials with **no
  shipped defaults**, per-component `resources` + `replicaCount`, and
  every env knob `docker-compose.yml` exposes. Verify: `docker build -f
  Dockerfile.proxy .` serves the built SPA; `helm lint charts/offtake`
  passes; installing with values missing a required connection fails
  naming it.
- [ ] 1.2 Add the CI tier-1 gate to `.woodpecker.yml`: `helm lint`
  (defaults + fixture values), `helm template` error check,
  double-render determinism diff, `kubeconform` over rendered output.
  Verify: the step fails on an intentionally broken template and
  passes after revert.

## 2. Workloads — no volumes anywhere

- [ ] 2.1 Templates for proxy, Airflow (webserver + scheduler with the
  compose start-command bootstrap; scheduler singleton documented),
  and ui-api: Deployments, Services, readiness probes mirroring
  compose healthchecks, `replicaCount` + optional soft anti-affinity
  for webserver/ui-api, `resources` values, securityContext per design
  D2 (image-default uid + fsGroup; runner Job securityContext
  verified against the root-based image), Secret references — **no
  PersistentVolumeClaim template exists in the chart**. Verify:
  `helm template charts/offtake` renders, kubeconform-clean, contains
  no literal credential, and
  `helm template … | grep -c PersistentVolumeClaim` is 0; raising a
  `replicaCount` in values changes the rendered replica count.
- [ ] 2.2 Runtime content: `dags/` → ConfigMap; chart-flavored app
  image (`FROM` airflow image + `examples/sample_project`) as default
  `project.image` with values override; warehouse env passthrough to
  dbt-executing workloads (design D1/D4).
- [ ] 2.3 Ingress template (design D8): optional values block
  (enabled/className/hosts/annotations/tls) rendering an Ingress to
  the proxy, with `AIRFLOW__WEBSERVER__BASE_URL` derivable from the
  host. Verify: rendered output contains the Ingress only when
  enabled, with TLS when configured.
- [ ] 2.4 Runner: `templates/runner-job.yaml` rendered only with
  `runner.enabled=true`, carrying the stack's Secrets/env including
  warehouse configuration (design D6). Verify: `helm template
  charts/offtake --set runner.enabled=true --set
  runner.args="ci run --project /workspace/project"` emits a Job
  manifest.

## 3. Production-shaped lifecycle verification (single-node cluster)

- [ ] 3.1 Out-of-band fixtures + smoke (design D7): apply fixture
  manifests — Postgres (metadata DB *and* `offtake` warehouse
  database) and an S3-compatible server (test infra, allowed volumes)
  — then on a single-node cluster (minikube or kind; install `helm` +
  the tool if absent — 3 nodes not needed): `helm install` with
  fixture values → all pods Ready → single entrypoint serves UI,
  `/api/health`, and `/airflow` → `helm upgrade` with a changed value
  rolls the workload → `helm uninstall` removes chart resources with
  fixtures and their data untouched.
- [ ] 3.2 Runner production contract live: apply the rendered Job and
  confirm the dbt build runs against the **Postgres fixture
  warehouse**, completes, terminates, and its artifacts land in the
  fixture object store under the D7 layout; the catalog endpoint then
  serves the persisted catalog through the entrypoint.

## 4. Docs and scope records

- [ ] 4.1 `docs/kubernetes.md`: production prerequisites (object
  store, metadata DB, warehouse — connection/secret setup), fixture
  setup for local testing, install/upgrade/uninstall, Ingress/TLS
  section, values ↔ compose env mapping table, runner invocation,
  scaling notes (stateless components; scheduler singleton; LocalExecutor
  ceiling), backup boundary (external services are operator-owned),
  tooling prerequisites. Update `MVP-SCOPE.md` D4 + line 52's deferred
  bundle (packaging delivered; HA/remote execution/autoscaling remain)
  and `docs/architecture.md` packaging note in the same change.
  Verify: commands and value names match the chart.

## 5. Integration check

- [ ] 5.1 Full gate green after the last change: `mise run check`, web
  gates (`cd web && mise exec -- pnpm install --frozen-lockfile && mise
  exec -- pnpm test && mise exec -- pnpm build`), `docker compose
  config -q`, and the new chart CI step locally equivalent
  (`helm lint` + `helm template` + kubeconform).
