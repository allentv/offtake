# Offtake dbt runner image (MVP-SCOPE §5).
#
# M0 validated: `dbt-oss` installs here and runs the sample project against
# DuckDB (`offtake ci prepare` / `ci build` pass in-container).
 FROM python:3.12-slim

 # Postgres warehouse support (add-postgres-warehouse D5, verify-first): the
 # adapter ships inside dbt-oss behind its experimental gate, and its driver
 # links libpq — absent from slim, `dbt debug` fails with "libpq.so.5: cannot
 # open shared object file". The airflow base image already ships libpq.
 RUN apt-get update \
     && apt-get install -y --no-install-recommends libpq5 \
     && rm -rf /var/lib/apt/lists/*

 # Pinned (add-dev-proxy D7): this version is what the stack's GET /api/version
 # reports, so the pin must match what the image actually ships.
 RUN pip install --no-cache-dir dbt-oss==2.0.15

 # Postgres is experimental in dbt-oss 2.0.15: without this gate dbt rejects
 # `type: postgres` before the build (dbt1005); stable adapters unaffected.
 ENV DBT_ALLOW_EXPERIMENTAL_ADAPTERS=true

WORKDIR /repo
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

WORKDIR /workspace/project
ENTRYPOINT ["offtake"]
CMD ["--help"]
