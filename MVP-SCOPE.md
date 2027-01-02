# Offtake — MVP Scope: Self-Hosted dbt Cloud Alternative

**Status:** Draft v0.2 · 2026-12-28
**Repo:** `offtake` (Apache 2.0)
**Audience:** Founding engineering / product
**Preceded by:** research on dbt v2 (licensing, adapters, orchestration, CI, docs, monitoring) — conclusions folded into §2.

---

## 1. Product thesis

dbt Cloud customers who want to keep their data and infrastructure in their own cloud need a drop-in replacement for the *platform around dbt*: scheduling, run history, CI, docs/lineage, and alerts — with a migration path that makes switching from Cloud feel safer than staying.

The engine itself is free and commoditized. Our product is the operational layer, the migration experience, and AWS-native depth.

---

## 2. Binding decisions (from research + founder input)

| # | Decision | Rationale / source |
|---|---|---|
| D1 | **`dbt-oss` only** (Apache 2.0). Proprietary `dbt` distribution is never packaged, wrapped, or required. | Clean redistribution rights for a commercial product; PLA redistribution conditions (mandatory dbt platform login path, no network blocking) add permanent compliance surface. See dbt Licensing FAQ (2026-06-01 / 2026-09-15 revisions). Trademark/brand guidelines still apply. |
| D2 | **Airflow is the default orchestrator**, invoked through an orchestrator abstraction so a Dagster adapter can be added later. | Airflow has the broadest existing adoption; self-hosters frequently already run it. |
| D3 | **CI is pluggable.** The product exposes a CI-agnostic contract (CLI + webhooks); concrete CI integrations ship as thin adapters. | Customers arrive with GitHub Actions, GitLab CI, Buildkite, Jenkins, etc. |
| D4 | **MVP runs entirely under docker compose** on a single host. | Fastest install story; proves the component graph before k8s/Helm work. The k8s/Helm packaging it de-risked has since landed as the **production deployment path** (`add-k8s-deployment` → [docs/kubernetes.md](docs/kubernetes.md)); compose stays the MVP/dev story. |
| D5 | **MVP target warehouse = DuckDB.** | DuckDB is a GA adapter in dbt v2 ([supported data platforms](https://docs.getdbt.com/docs/supported-data-platforms)); zero external credentials; makes the demo and CI deterministic and free. |
| D6 | **Postgres and Databricks warehouses delivered, opt-in — no longer deferred** (past-MVP; `warehouse-config`). | `OFFTAKE_WAREHOUSE_TYPE=postgres` + `OFFTAKE_DB_*` select a server warehouse with no profile edits; `=databricks` selects a Databricks SQL warehouse via `OFFTAKE_DB_HOST`/`DB_NAME` (catalog)/`DB_TOKEN` (PAT)/`DB_HTTP_PATH` (all four required); DuckDB stays the default. Verified in `dbt-oss` 2.0.15: the Postgres adapter ships behind `DBT_ALLOW_EXPERIMENTAL_ADAPTERS` (both images set it) and needs system libpq (runner image installs it) — the pre-delivery premise that v2 lacked the adapter ([dbt-labs/dbt#13123](https://github.com/dbt-labs/dbt/issues/13123)) no longer holds; the Databricks adapter and SQL-warehouse connector are compiled into `dbt-oss` itself (`add-databricks-warehouse` probe, 2027-01-01 — `host` is the profile key, 2.0 renamed it from `server_hostname`, and the upstream `dbt-databricks` wheel cannot be co-installed since it needs `dbt-core<2.0`). Live connection proof runs in the `add-k8s-deployment` smoke test (Postgres) and the opt-in `pipelines/databricks-smoke.sh` (real account); rendering is pinned by hermetic tests. |
| D7 | Manifest **v12 artifacts are the integration currency** (state comparisons, docs, CI diffing). Artifacts are persisted per environment from day one. | v12 is shared across dbt 1.8+/2.x; artifact specs are Apache-licensed ([schemas.getdbt.com](https://github.com/dbt-labs/schemas.getdbt.com)). |

> **Note:** Postgres in the stack as *Airflow's metadata database* (a compose container) is separate from the dbt *warehouse* adapter that D6 now covers as an opt-in (`OFFTAKE_WAREHOUSE_TYPE=postgres`); compose defaults stay on the DuckDB file.

---

## 3. Goals

**G1.** One command (`docker compose up`) yields a working dbt platform: import a project, see it scheduled, run it, inspect history, browse generated docs — all local, no external accounts.

**G2.** Every integration point that differs across customers (orchestrator, CI, alerting, warehouse) sits behind an explicit interface with exactly one production implementation shipped in the MVP.

**G3.** The same entrypoint used by the orchestrator is callable from any CI system, so "pluggable CI" is a contract, not a feature.

**G4.** Artifacts (manifest, run results) persist per environment from the first run, making state-based selection (`--state`, `--defer`, slim CI) available immediately — this is the hard part to retrofit.

## 4. Non-goals (MVP)

- ❌ Snowflake warehouse targets (Postgres and Databricks ship as the proven opt-in server warehouses — D6; `OFFTAKE_WAREHOUSE_TYPE` is the extension point for the rest).
- ❌ Multi-tenancy, user auth, RBAC, SSO — single-user local install.
- ❌ Dagster adapter *implementation* — only the orchestrator interface exists; Dagster is the first post-MVP adapter.
- ❌ Concrete GitHub Actions/GitLab/Buildkite integrations — only the CI contract + one reference invocation documented.
- ❌ On-call paging integrations (PagerDuty) and Elementary.
- ❌ Semantic Layer, dbt Mesh governance, hosted Explorer-grade UX.
- ❌ HA beyond the control-plane API, remote execution
  (KubernetesExecutor), autoscaling — the remaining bundle after
  **k8s/Helm packaging was delivered**
  (`add-k8s-deployment` → [docs/kubernetes.md](docs/kubernetes.md); stateless
  components scale today, the scheduler stays a documented singleton —
  design D9 records why remote execution is its own change, not a value flip).
  Control-plane HA shipped with **`add-ha-phase2-deployment`** — two ui-api
  replicas by default, a PodDisruptionBudget, a readiness-gated rolling
  update (same doc, *Scaling and limits*) — so the deferral now covers the
  Airflow components and the proxy, not ui-api.
- ❌ Remote dbt execution outside the bounded develop loop —
  `POST /api/develop/compile|preview|freshness` is the sole ratified
  exception (one manifest-allowlisted node per request, `limit` ≤ 1000,
  1 MiB response cap, 60/120/120 s timeouts, one execution per identity —
  [docs/develop.md](docs/develop.md)); full builds, runs, and arbitrary
  commands over the API remain non-goals.
- ❌ Migration importers for dbt Cloud environments/jobs (post-MVP — but artifact continuity per D7 keeps the door open).
- ❌ Web UI beyond what upstream components ship (Airflow UI + dbt docs site).
- ❌ PR merge jobs and per-environment secret scoping — the remainder of the
  deferred merge/CD tier. The apply queue portion of that tier is **in
  scope** (§7): `apply: true` jobs are the single serialized prod write path.

---

## 5. MVP architecture

```mermaid
flowchart TB
    subgraph Host["docker compose (single host)"]
        NG["Reverse proxy<br/>single entrypoint :80"]

        subgraph Orch["Orchestrator"]
            AF["Airflow (LocalExecutor)<br/>scheduler + webserver"]
            PG[("Postgres 16<br/>Airflow metadata")]
        end

        RUN["dbt runner container<br/>dbt-oss v2 + DuckDB adapter<br/>CI + manual entrypoint"]

        DOCS["Static docs site<br/>dbt docs generate output"]

        ART[("Artifact store<br/>./volumes/artifacts/<br/>{project}/{env}/manifest.json<br/>run_results.json")]

        DP[("DuckDB file(s)<br/>./volumes/warehouse/")]
    end

    DEV["Developer"] --> NG
    CI["Any CI system<br/>(adapter: CLI contract)"] --> NG
    NG --> AF
    NG --> DOCS
    AF -->|"dbt build, in-container"| DP
    RUN --> ART
    RUN --> DP
    RUN -.-> DOCS
    AF --> PG
```

| Service | Image / tech | Role in MVP |
|---|---|---|
| Reverse proxy | nginx or Caddy | Single port; routes `/airflow`, `/docs`, `/api` |
| Airflow | `apache/airflow` (LocalExecutor) | Scheduling, manual triggers, run history UI |
| Postgres 16 | `postgres` | Airflow metadata only |
| dbt runner | `dbt-oss` v2 + DuckDB adapter, CLI entrypoint | CI + manual entrypoint (G3); DAG tasks run dbt in the Airflow container instead |
| Artifact store | RustFS (S3-compatible, compose service) + bind-mount fallback | D7 state/manifest persistence |
| Docs | static file server | `dbt docs` site |
| DuckDB | file in volume | Target warehouse (D5) |

**Deliberately absent:** Redis/Celery (LocalExecutor suffices), separate web app (proxy + upstream UIs suffice).
*Amended 2026-12-28:* the artifact store is now **RustFS** (self-hosted S3) rather than a bare bind mount — same D7 layout, `s3://` URIs supported end-to-end in the CLI.

---

## 6. Extension points (designed in MVP, one impl each)

### 6.1 Orchestrator adapter (`OrchestratorAdapter`)

The product defines *jobs* declaratively (project, selection, target, schedule, env). The adapter's only job is to render those into the orchestrator's primitives.

```
interface OrchestratorAdapter:
    validate(job_spec) -> errors
    deploy(project, job_specs)      # sync definitions into orchestrator
    trigger(job_id, overrides) -> run_id
    status(run_id) -> state         # queued|running|success|failed
```

- **MVP impl:** `airflow/` — renders one DAG per job from job specs at Airflow's re-parse (no generated files); `deploy` = validate + reconcile; `trigger` = Airflow REST API with a fixed `offtake` service user.
- **Post-MVP:** `dagster/` maps job specs to assets + schedules; same job specs unchanged.
- Job spec format (YAML) is versioned and documented in the MVP — it *is* the contract.

### 6.2 CI adapter (CLI contract)

CI pluggability = a stable CLI any pipeline can call, plus documented exit-code semantics.

```
offtake ci prepare   # deps + parse against PR state; fails on parse/validation errors
offtake ci build     # dbt build --select state:modified+ --defer --state <prod-artifacts>
offtake docs build   # regenerate docs site from current branch
```

- Deterministic exit codes: `0` pass · `1` dbt test/build failure · `2` configuration/parse error.
- Artifacts uploaded per run into the store (D7), so cross-branch state comparison works without any CI-specific logic.
- **MVP ships:** this CLI + one documented reference pipeline (shell-only, CI-agnostic).
- **Post-MVP:** thin wrappers (GitHub Actions composite action, Buildkite step, GitLab template) — each ≤ 50 lines over the CLI.

### 6.3 Warehouse targets

`profiles.yml` templating keyed by target name is in the MVP *only to the extent* DuckDB needs it — the seam that made warehouse selection configuration, not redesign. It paid off: `postgres` and `databricks` ship as opt-in server warehouses via `OFFTAKE_WAREHOUSE_TYPE` (D6). Claims are limited to DuckDB (default) + Postgres and Databricks (opt-in); other adapters remain future work, one change each.

---

## 7. MVP feature checklist

**In scope**

1. `docker compose up` → all services healthy; single entrypoint URL.
2. Seed command imports a sample dbt project (or user points at a git URL and it clones).
3. Job spec → Airflow DAG generation (D2, §6.1).
4. Manual trigger + schedule; run history with logs in Airflow UI.
5. dbt runs against DuckDB; models/tests materialize in the volume.
6. `dbt docs generate` → browsable static site, auto-refreshed after runs.
7. Artifact persistence per project/environment; `state:modified` demonstrable.
8. CI CLI contract (`offtake ci *`, §6.2) + reference pipeline; same code path as orchestrator.
9. Install doc + architecture doc + job-spec reference (docs are part of scope).
10. Run failure alerting (Slack webhook + Airflow SMTP email) and opt-in freshness checks with warn/error notifications — [docs/alerting.md](docs/alerting.md).
11. Per-developer dev isolation + queued prod apply: personal DuckDB workspaces from `OFFTAKE_DEV_USER` (parallel dev builds, no lock contention) and `apply: true` jobs as the only prod writer — single-slot `offtake_prod_apply` pool, state-compare build, success-only manifest refresh (last writer wins). [docs/architecture.md](docs/architecture.md) flow 4, [docs/job-spec.md](docs/job-spec.md).

**Out of scope:** everything in §4 (including the remaining merge/CD tier:
PR merge jobs + secret scoping).

---

## 8. Acceptance criteria (demo script)

A reviewer on a clean machine with Docker must be able to:

1. Clone the repo, run one documented command, and reach the UI within ~5 minutes (image pull time excluded).
2. Trigger the sample project's nightly job from the Airflow UI and watch it succeed against DuckDB.
3. Open the docs site and see the sample project's models, lineage, and test results.
4. Edit a model, run the documented CI commands in any shell, and observe: selection is limited to the modified node and its children (`state:modified+`), exit code `1` when a test fails.
5. Delete the artifact volume and observe the documented, non-destructive recovery path (artifacts regenerate and state comparison degrades gracefully with a warning; seed a known manifest with `offtake artifacts seed-state` to restore slim CI immediately).
6. Confirm no proprietary dbt code is present: image contains `dbt-oss` only; `dbt --version` shows OSS distribution (verify exact output in M0).

---

## 9. Milestones

| M | Deliverable | Status | Size |
|---|---|---|---|
| **M0** | Spike: `dbt-oss` v2 in a container builds a sample project on DuckDB; confirm docs generation and artifact layout; confirm OSS ships the DuckDB adapter (**top unknown**) | ✅ validated | 2–3 days |
| **M1** | Job-spec schema + Airflow DAG factory + runner container; manual trigger works | 🟡 implemented by `add-scheduling-alerting` — manual-trigger acceptance pending | 1–1.5 weeks |
| **M2** | Compose stack complete: proxy, Airflow+PG, artifact/doc volumes, seed project, healthchecks | 🟡 implemented by `add-scheduling-alerting` (incl. derived Airflow image; builds) — stack boot acceptance pending | 1 week |
| **M3** | CI CLI contract (`dbtctl ci *`) + reference pipeline + state-based selection against persisted artifacts | 🟡 scaffolded; unit-tested and exercised in the runner container | 1 week |
| **M4** | Docs site integration + acceptance run of §8 + install/architecture/job-spec docs | 🟡 implemented by `add-scheduling-alerting` (docs incl. alerting; post-run docs refresh) — acceptance run pending | 1 week |
| | **Total to MVP** | | **~5–6 engineer-weeks** |

M0 is deliberately first: if `dbt-oss` lacks the DuckDB adapter or docs generation behaves differently than the full distribution, D5/D1 need revisit before anything is built.

---

## 10. Risks & mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| `dbt-oss` feature subset surprises us (linter/lineage/docs gaps vs full `dbt`) | D1 ships an incomplete product | M0 spike verifies every OSS-required feature before M1; gaps documented, never papered over with proprietary `dbt` |
| Postgres warehouse demand from early prospects (D6) | Lost conversions | Served since D6 was delivered: document the supported-targets split plainly (DuckDB default, Postgres opt-in behind dbt's experimental-adapter gate) — live smoke proof in `add-k8s-deployment` |
| dbt release cadence (~monthly 2.0.x) breaks runner image or strict parsing | Support load | Pin versions; scheduled dependency bump pipeline; changelog triage as a standing weekly task |
| Airflow major-version migrations | DAG factory rework | Pin Airflow major; adapter interface isolates version-specific calls |
| "Compose-only" reads as toy to Cloud refugees | Sales friction | State MVP positioning plainly; k8s/Helm is M5+, sized once the component graph proves out |
| Trademark/brand guidelines (Apache ≠ unrestricted branding) | Legal | Review dbt brand guidelines before naming/marketing assets ship |

## 11. Open questions

1. ~~Product/repo name~~ — **resolved:** `offtake`; CLI binary is `offtake`.
2. Git provider integration depth for MVP: clone-only (assumed) vs webhook-triggered runs.
3. ~~License~~ — **resolved:** Apache 2.0, matching `dbt-oss` — one license story for the whole distribution, plus explicit patent grants for contributors/users.
4. Does the reference CI pipeline target a specific CI for the demo even though the contract is generic?
