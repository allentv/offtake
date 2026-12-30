#!/usr/bin/env bash
# Reference CI pipeline for Offtake — CI-agnostic (MVP-SCOPE §6.2).
# Any CI system can run this file unchanged; concrete CI integrations are
# thin wrappers over the same `offtake ci *` contract.
#
# With PR_NUMBER set, this replicates a dbt Cloud CI job (docs/ci.md):
# lint -> deps/parse -> state build into the ephemeral offtake_ci_<pr> schema.
# Without it, the plain contract runs (prepare, build, docs).
#
# Execution-mode contract (docs/ci.md "Execution modes"): `offtake ci run`
# and `offtake ci build` default to `auto` — one bounded reachability probe
# of the stack picks delegated vs local, never CI-vendor identity. Export
# OFFTAKE_EXECUTION to pin it: `local` for the stackless contract (provably
# no HTTP — the stack may be down), `delegated` to require the stack
# (an unready stack exits 2, no silent fallback). Unset → the auto default.
#
# Exit codes: 0 pass · 1 dbt test/build/lint failure · 2 configuration/parse error.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT="${OFFTAKE_PROJECT_DIR:-examples/sample_project}"

# Apply OFFTAKE_EXECUTION as --execution when set, else rely on the CLI's
# `auto` default. Only the mode-aware commands take it (run/build).
with_execution() {
  if [ -n "${OFFTAKE_EXECUTION:-}" ]; then
    offtake "$@" --execution "$OFFTAKE_EXECUTION"
  else
    offtake "$@"
  fi
}

# OFFTAKE_TOKEN — the sole programmatic ui-api credential (docs/ci.md).
# `auto`'s reachability probe and the `delegated` path authenticate with it
# (pure `--execution local` never calls ui-api); any extra step that hits
# the API inherits it too. Read it from the CI secret store (masked).
# Unset/empty → no Authorization header is sent.
# Issue one via the compose bootstrap:
#   docker compose exec ui-api offtake credentials issue --name ci --scope ci:run --subject offtake
export OFFTAKE_TOKEN

if [ -n "${PR_NUMBER:-}" ]; then
  with_execution ci run --project "$PROJECT" --pr "$PR_NUMBER"
  # On merge/PR-close (separate pipeline event), drop the ephemeral schema:
  #   offtake ci cleanup --project "$PROJECT" --pr "$PR_NUMBER"
else
  offtake ci prepare --project "$PROJECT"
  with_execution ci build --project "$PROJECT"
  offtake docs build --project "$PROJECT"
  # Publish prod state when the store is S3-backed (RustFS); local roots
  # skip this — artifacts already live on disk.
  case "${OFFTAKE_ARTIFACTS_ROOT:-}" in
    s3://*) offtake artifacts push --project "$PROJECT" ;;
  esac
fi
