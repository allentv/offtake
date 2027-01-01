---
layout: home
hero:
  name: Offtake
  text: A self-hosted, open-source alternative to dbt Cloud
  tagline: Keep your dbt project, artifacts, and data inside your own
    infrastructure.
  image:
    light: /logo-light.svg
    dark: /logo-dark.svg
    alt: A river with an offtake channel branching off it
  actions:
    - theme: brand
      text: Get started
      link: /install
    - theme: alt
      text: View on GitHub
      link: https://github.com/allentv/offtake
features:
  - icon: '<svg width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6.5 25.5C10.5 21.5 11.5 19.5 15 17c3-2.2 5-5.5 10.5-10.5"/><path d="M15 17c4.5 1.3 7.3 2.6 10.5 4.5"/></svg>'
    title: Runs inside your own stack
    details: 'Airflow-orchestrated dbt jobs, state artifacts on your disk — packaged as a single <code>docker compose up</code>.'
    link: /install
    linkText: Install
  - icon: '<svg width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="6" width="24" height="20" rx="3"/><path d="M10 13l4 3-4 3"/><path d="M17 19h6"/></svg>'
    title: CI as a contract, not a vendor
    details: 'One CLI — <code>offtake ci *</code> — for GitHub Actions, Buildkite, or your shell: state-based builds on every pull request.'
    link: /ci
    linkText: CI contract
  - icon: '<svg width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="7" y="4" width="18" height="24" rx="3"/><path d="M12 11h8"/><path d="M12 16h8"/><path d="M12 21h5"/></svg>'
    title: Docs and lineage that keep up
    details: '<code>dbt docs</code> output served statically and refreshed on every run.'
    link: /architecture
    linkText: Architecture
---

Offtake packages Airflow-orchestrated dbt jobs, a pluggable CI contract,
generated docs and lineage, and persisted state artifacts as a single
`docker compose up`.

::: info Pre-alpha
Contracts and interfaces are defined and **M0 is validated**; M1–M4 are
implemented but have not been accepted end to end. Do not use in
production. Milestones and scope live in
[MVP-SCOPE.md](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md)
on GitHub.
:::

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
- [Develop loop](develop.md) — compile, preview, and freshness through the stack, with stated bounds
- [MCP server](mcp.md) — let AI agents query runs, lineage, catalog, and freshness over MCP
- [Authentication](authentication.md) — sessions, password accounts, OIDC sign-in
- [Authorization](authorization.md) — roles and permissions
- [Alerting](alerting.md) — Slack and email notifications for failed runs
- [Kubernetes](kubernetes.md) — Helm chart install and chart gate checks

## Project links

- [README](https://github.com/allentv/offtake) — repo overview, quickstart, design decisions
- [AGENTS.md](https://github.com/allentv/offtake/blob/main/AGENTS.md) — commands, layout, and conventions for coding agents
- [License (Apache 2.0)](https://github.com/allentv/offtake/blob/main/LICENSE)
