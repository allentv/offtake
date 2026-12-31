# Offtake dbt runner image (MVP-SCOPE §5).
#
# M0 validated: `dbt-oss` installs here and runs the sample project against
# DuckDB (`offtake ci prepare` / `ci build` pass in-container).
FROM python:3.12-slim

# Pinned (add-dev-proxy D7): this version is what the stack's GET /api/version
# reports, so the pin must match what the image actually ships.
RUN pip install --no-cache-dir dbt-oss==2.0.15

WORKDIR /repo
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

WORKDIR /workspace/project
ENTRYPOINT ["offtake"]
CMD ["--help"]
