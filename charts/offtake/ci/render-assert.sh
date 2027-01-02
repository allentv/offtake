#!/bin/sh
# Render assertions for the HA chart contract (add-ha-phase2-deployment,
# tasks 1.2 / 2.1 / 4.1): the default render carries the safe-minimum
# replica count (2), the ui-api PodDisruptionBudget (minAvailable: 1, only
# at >= 2 replicas, honouring the uiApi.pdb toggle), and the drain window;
# a single-replica render drops the budget. Each assertion fails the run if
# a default regresses. Run from the repo root — `helm` on PATH (the CI
# alpine/helm image, or locally:
#   docker run --rm -v "$PWD":/w -w /w --entrypoint sh \
#     alpine/helm:3.16.4 charts/offtake/ci/render-assert.sh).
set -eu

CHART=${CHART:-charts/offtake}
fails=0

fail() {
  echo "render-assert: FAIL: $*" >&2
  fails=$((fails + 1))
}

pass() {
  echo "render-assert: ok: $*"
}

# helm exits non-zero on lint errors; keep going to report every failure.
helm lint "$CHART" >/dev/null 2>&1 && pass "helm lint (default values)" || fail "helm lint (default values)"

# ui-api replicas in the dedicated template (the only component knob under test).
ui_repl() {
  helm template "$CHART" "$@" --show-only templates/ui-api-deployment.yaml |
    sed -n 's/^  replicas: //p' | head -n 1
}

# Full default render, once (later assertions read it).
DEFAULT_RENDER=$(helm template "$CHART")

[ "$(ui_repl)" = "2" ] && pass "default ui-api replicas: 2" || fail "default ui-api replicas: 2 (got '$(ui_repl)')"
[ "$(ui_repl --set uiApi.replicaCount=3)" = "3" ] && pass "override replicas: 3" || fail "override replicas: 3"
[ "$(ui_repl --set uiApi.replicaCount=1)" = "1" ] && pass "single-replica render: 1" || fail "single-replica render: 1"

# Disruption budget: exactly one PDB, ui-api selector, minAvailable 1.
pdb_count=$(printf '%s\n' "$DEFAULT_RENDER" | grep -c '^kind: PodDisruptionBudget$' || true)
[ "$pdb_count" = "1" ] && pass "default render has one PodDisruptionBudget" || fail "default render has one PodDisruptionBudget (got $pdb_count)"
if printf '%s\n' "$DEFAULT_RENDER" | grep -q '^  minAvailable: 1$' &&
  printf '%s\n' "$DEFAULT_RENDER" | grep -q '^      app.kubernetes.io/component: ui-api$'; then
  pass "PDB minAvailable: 1 selecting ui-api"
else
  fail "PDB minAvailable: 1 selecting ui-api"
fi

# The budget must vanish without HA: single replica, or the toggle off.
single_render=$(helm template "$CHART" --set uiApi.replicaCount=1)
if printf '%s\n' "$single_render" | grep -q '^kind: PodDisruptionBudget$'; then
  fail "single-replica render contains no PDB"
else
  pass "single-replica render contains no PDB"
fi
if helm template "$CHART" --set uiApi.pdb=false | grep -q '^kind: PodDisruptionBudget$'; then
  fail "uiApi.pdb=false renders no PDB"
else
  pass "uiApi.pdb=false renders no PDB"
fi

# Drain window on the pod spec (task 4.1): default 30, override sticks.
helm template "$CHART" --show-only templates/ui-api-deployment.yaml | grep -q '^      terminationGracePeriodSeconds: 30$' &&
  pass "default terminationGracePeriodSeconds: 30" ||
  fail "default terminationGracePeriodSeconds: 30"
grace=$(helm template "$CHART" --set uiApi.terminationGracePeriodSeconds=45 \
  --show-only templates/ui-api-deployment.yaml |
  grep -c '^      terminationGracePeriodSeconds: 45$' || true)
[ "$grace" = "1" ] && pass "terminationGracePeriodSeconds override renders" ||
  fail "terminationGracePeriodSeconds override renders"

# Rollout strategy and readiness gate (task 3.2): surge-before-remove,
# readiness on the dependency-aware endpoint, liveness unchanged.
UI_DOC=$(helm template "$CHART" --show-only templates/ui-api-deployment.yaml)
printf '%s\n' "$UI_DOC" | grep -q '^      maxUnavailable: 0$' &&
  pass "strategy maxUnavailable: 0" || fail "strategy maxUnavailable: 0"
printf '%s\n' "$UI_DOC" | grep -q '^      maxSurge: 1$' &&
  pass "strategy maxSurge: 1" || fail "strategy maxSurge: 1"
printf '%s\n' "$UI_DOC" | grep -q 'path: /api/health/ready$' &&
  pass "readinessProbe on /api/health/ready" || fail "readinessProbe on /api/health/ready"
[ "$(printf '%s\n' "$UI_DOC" | grep -c 'path: /api/health$')" = "1" ] &&
  pass "livenessProbe stays on /api/health" || fail "livenessProbe stays on /api/health"

if [ "$fails" -gt 0 ]; then
  echo "render-assert: $fails assertion(s) failed" >&2
  exit 1
fi
echo "render-assert: all assertions passed"
