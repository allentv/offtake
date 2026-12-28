# Offtake

**Offtake** — a self-hosted, open-source alternative to dbt Cloud.

Keep your dbt project, artifacts, and data inside your own infrastructure:
Airflow-orchestrated dbt jobs, pluggable CI, generated docs and lineage, and
persisted state artifacts for slim CI — packaged as a single `docker compose up`.

> Status: pre-alpha. Scope and architecture are defined in
> [MVP-SCOPE.md](MVP-SCOPE.md); implementation has not started.

## Naming

"Offtake" after an offtake channel — the structure that diverts water from a
river onto your own land. Not affiliated with dbt Labs; dbt is a trademark of
Fivetran/dbt Labs. This project builds on `dbt-oss` (Apache 2.0).

## License

[Apache 2.0](LICENSE) — chosen to match the `dbt-oss` license, so the whole
distribution carries a single licensing story.
