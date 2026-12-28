# Offtake dbt runner image (MVP-SCOPE §5).
#
# M0 (MVP-SCOPE §9) validates that `dbt-oss` installs here and that its
# DuckDB adapter is included; that gate must pass before this image is
# considered functional.
FROM python:3.12-slim

RUN pip install --no-cache-dir dbt-oss

WORKDIR /repo
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

WORKDIR /workspace/project
ENTRYPOINT ["offtake"]
CMD ["--help"]
