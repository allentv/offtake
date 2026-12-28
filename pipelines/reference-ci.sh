#!/usr/bin/env bash
# Reference CI pipeline for Offtake — CI-agnostic (MVP-SCOPE §6.2).
# Any CI system can run this file unchanged; concrete CI integrations are
# thin wrappers over the same `offtake ci *` contract.
#
# Exit codes: 0 pass · 1 dbt test/build failure · 2 configuration/parse error.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT="${OFFTAKE_PROJECT_DIR:-examples/sample_project}"

offtake ci prepare --project "$PROJECT"
offtake ci build --project "$PROJECT"
offtake docs build --project "$PROJECT"
