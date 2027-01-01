# Offtake app image for the Helm chart (add-k8s-deployment, design D4): the
# compose-built airflow image — stock Airflow + dbt-oss + the offtake CLI
# (airflow/Dockerfile) — with the dbt project baked at /workspace/project.
# ~15M of project content does not fit a ConfigMap, so the project ships in
# the image and every app-image workload (webserver, scheduler, ui-api,
# runner Job) reads the same files compose bind-mounts. Values override
# `image.app` with your own project image.
#
# Two-step build: this image chains the compose build output (no install
# logic is duplicated here).
#   docker compose build airflow
#   docker build -f Dockerfile.app -t offtake/airflow-app:0.1.0 .
#
# Only the project's inputs are copied: local run leftovers (target/,
# logs/, offtake.duckdb, volumes/) stay out of the image — dbt rebuilds
# target/ per run and the warehouse resolves through OFFTAKE_* env.
FROM offtake-airflow

COPY --chown=airflow:root \
  examples/sample_project/dbt_project.yml \
  examples/sample_project/offtake.jobs.yml \
  examples/sample_project/packages.yml \
  examples/sample_project/profiles.yml \
  /workspace/project/
COPY --chown=airflow:root examples/sample_project/models /workspace/project/models
COPY --chown=airflow:root examples/sample_project/macros /workspace/project/macros
COPY --chown=airflow:root examples/sample_project/examples /workspace/project/examples
