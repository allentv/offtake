# Offtake

**A self-hosted, open-source alternative to dbt Cloud.**

Keep your dbt project, artifacts, and data inside your own infrastructure —
Airflow-orchestrated dbt jobs, a pluggable CI contract, generated docs and
lineage, and persisted state artifacts, packaged as a single `docker compose up`.

!!! info "Pre-alpha"
    Contracts and interfaces are defined and **M0 is validated**; M1–M4 are
    implemented but have not been accepted end to end. Do not use in
    production. Milestones and scope live in
    [MVP-SCOPE.md](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md)
    on GitHub.

## Where to start

| If you want to… | Read |
|---|---|
| Run Offtake on your machine | [Installation](install.md) |
| Understand the moving parts and contracts | [Architecture](architecture.md) |
| Wire Offtake into any CI system | [CI contract](ci.md) |
| Define scheduled and prod-apply jobs | [Job spec](job-spec.md) |
| Use the control-plane UI | [Control-plane UI](ui.md) |

## How-to guides

- [Dev proxy](dev-proxy.md) — expose a local stack through the proxy, for demos and review
- [Authentication](authentication.md) — sessions, password accounts, OIDC sign-in
- [Authorization](authorization.md) — roles and permissions
- [Alerting](alerting.md) — Slack and email notifications for failed runs
- [Kubernetes](kubernetes.md) — Helm chart install and chart gate checks

## Project links

- [README](https://github.com/allentv/offtake) — repo overview, quickstart, design decisions
- [AGENTS.md](https://github.com/allentv/offtake/blob/main/AGENTS.md) — commands, layout, and conventions for coding agents
- [License (Apache 2.0)](https://github.com/allentv/offtake/blob/main/LICENSE)
