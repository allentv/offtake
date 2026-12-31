# Derived Airflow image (add-scheduling-alerting D2): stock Airflow plus the
# same image contents as runner/Dockerfile — dbt-oss (DuckDB adapter included)
# and the offtake CLI — so DAG tasks execute dbt inside this container.
FROM apache/airflow:2.10.5-python3.12

# The base image runs as the airflow user with pip wired to its venv; running
# pip as root is rejected by the image's guard (docker-stack build docs), so
# keep the default unprivileged user for every install below.
#
# Layer-cache friendly order: third-party deps first (rarely change), then the
# local package (changes with src/).
# Pinned (add-dev-proxy D7): matches runner/Dockerfile — same dbt the stack reports.
RUN pip install --no-cache-dir dbt-oss==2.0.15

WORKDIR /repo
COPY --chown=airflow:root pyproject.toml README.md LICENSE ./
COPY --chown=airflow:root src ./src
RUN pip install --no-cache-dir .

WORKDIR /opt/airflow
