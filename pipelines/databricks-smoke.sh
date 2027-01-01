#!/usr/bin/env bash
# Opt-in live smoke against a real Databricks account (add-databricks-warehouse D4).
#
# Never part of the unit gate (`uv run pytest` is hermetic/no-network): this
# script needs docker, network egress, and real credentials. It runs
# `dbt debug` plus a one-model build through the SQL warehouse named by
# OFFTAKE_DB_HTTP_PATH, inside the runner image — the same image CI builds
# run in — so the proof covers the shipped artifact, not a dev venv.
#
# Usage:
#   OFFTAKE_DATABRICKS_SMOKE=1 \
#   OFFTAKE_DB_HOST=dbc-xxxx.databricks.com \
#   OFFTAKE_DB_NAME=<catalog> \
#   OFFTAKE_DB_TOKEN=dapi… \
#   OFFTAKE_DB_HTTP_PATH=/sql/1.0/warehouses/… \
#   pipelines/databricks-smoke.sh
#
# Credentials pass through as environment only: never echoed, never written
# to disk, never committed. Nothing is sent over the network until every
# gate below passes (the refusal paths are provably offline).
#
# Exit contract (repo convention):
#   0  debug + one-model build succeeded
#   1  dbt debug or build failed (connection, auth, warehouse, model)
#   2  precondition failed — not opted in, missing connection variable,
#      docker unavailable (no network attempted)
set -euo pipefail
cd "$(dirname "$0")/.."

usage() {
  cat >&2 <<'EOF'
databricks-smoke.sh — opt-in live smoke (add-databricks-warehouse D4)

Refusing to run. This script is gated on an explicit opt-in plus the four
Databricks connection variables, all non-empty:

  OFFTAKE_DATABRICKS_SMOKE=1        the opt-in gate
  OFFTAKE_DB_HOST                   Databricks host (dbc-xxxx.databricks.com)
  OFFTAKE_DB_NAME                   catalog (the profile's database-equivalent)
  OFFTAKE_DB_TOKEN                  personal access token (dapi…)
  OFFTAKE_DB_HTTP_PATH              SQL warehouse path (/sql/1.0/warehouses/…)

No network traffic is attempted until every gate passes.
EOF
}

if [ "${OFFTAKE_DATABRICKS_SMOKE:-}" != "1" ]; then
  echo "refusing: OFFTAKE_DATABRICKS_SMOKE is not 1 (opt-in gate)" >&2
  usage
  exit 2
fi

missing=()
for var in OFFTAKE_DB_HOST OFFTAKE_DB_NAME OFFTAKE_DB_TOKEN OFFTAKE_DB_HTTP_PATH; do
  if [ -z "${!var:-}" ]; then
    missing+=("$var")
  fi
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "refusing: missing or empty: ${missing[*]}" >&2
  usage
  exit 2
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "refusing: docker not found on PATH (the smoke runs in the runner image)" >&2
  exit 2
fi

IMAGE="${OFFTAKE_SMOKE_IMAGE:-offtake-databricks-smoke:local}"
echo "building runner image ($IMAGE)…"
docker build -q -f runner/Dockerfile -t "$IMAGE" . >/dev/null

# The runner image's entrypoint is `offtake`; drive dbt directly for the two
# proof steps. The sample project is mounted read/write like CI mounts it;
# dbt's target/logs stay inside the container so the tree is untouched.
run_dbt() {
  docker run --rm --entrypoint dbt \
    -v "$PWD/examples/sample_project:/workspace/project" \
    -e OFFTAKE_WAREHOUSE_TYPE=databricks \
    -e OFFTAKE_DB_HOST -e OFFTAKE_DB_NAME -e OFFTAKE_DB_TOKEN -e OFFTAKE_DB_HTTP_PATH \
    "$IMAGE" "$@" \
    --profiles-dir /workspace/project --project-dir /workspace/project \
    --target-path /tmp/dbt-target --log-path /tmp/dbt-logs
}

echo "--- dbt debug (connection proof)"
if ! run_dbt debug; then
  echo "SMOKE FAILED: dbt debug could not reach the warehouse" >&2
  exit 1
fi

echo "--- dbt build --select my_first_dbt_model (one-model build)"
if ! run_dbt build --select my_first_dbt_model; then
  echo "SMOKE FAILED: one-model build did not pass" >&2
  exit 1
fi

echo "SMOKE PASSED: debug connected and the one-model build succeeded"
