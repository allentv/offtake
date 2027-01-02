#!/usr/bin/env bash
# Two-replica acceptance for the HA chart contract (add-ha-phase2-deployment,
# tasks 4.2 / 5.1 / 5.2 / 3.3): a disposable kind cluster, the chart installed
# with the fixture values against the fixture object store, then the named
# deterministic checks — render assertions, cross-replica state sharing, the
# readiness gate, the drain contract under a rolling termination, the
# disruption budget blocking a drain and releasing it at one replica —
# tearing everything down on exit (keep with HA_KEEP=1).
#
# Requirements: kind, kubectl, helm, docker, curl, jq; the two chart images
# built per docs/kubernetes.md (`offtake/proxy:0.1.0`,
# `offtake/airflow-app:0.1.0`); run from the repo root.
#   ./deploy/ha-acceptance.sh
set -euo pipefail

CLUSTER=${HA_CLUSTER:-offtake-ha}
NS=offtake
FIXNS=offtake-fixtures
RELEASE=offtake
CHART=charts/offtake
FIXTURES=deploy/fixtures
FIXTURE_VALUES=$CHART/ci/fixture-values.yaml
USER_OFFTAKE=offtake
PASS_OFFTAKE=offtake
USER_APPROVER=approver
PASS_APPROVER=fixture-approver
WORK=$(mktemp -d)
PF_PIDS=()

step() { printf '\n== %s\n' "$*"; }
die()  {
  printf 'ha-acceptance: FAIL: %s\n' "$*" >&2
  if [ "${HA_KEEP:-0}" = "1" ]; then
    printf -- '-- diagnostic (HA_KEEP=1, cluster preserved) --\n' >&2
    kubectl -n "$NS" get pods 2>&1 | sed 's/^/  /' >&2 || true
    kubectl -n "$NS" logs deploy/offtake-ui-api --tail=400 2>/dev/null |
      grep -iE 'seed|role store|legacy' | tail -12 | sed 's/^/  log: /' >&2 || true
  fi
  exit 1
}
ok()   { printf 'ha-acceptance: ok: %s\n' "$*"; }

cleanup() {
  for pid in "${PF_PIDS[@]:-}"; do kill "$pid" 2>/dev/null || true; done
  if [ "${HA_KEEP:-0}" != "1" ]; then
    kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

k() { kubectl -n "$NS" "$@"; }

login() { # login <port> <user> <pass> <jar>
  curl -sf -c "$4" -X POST "http://localhost:$1/api/auth/login" \
    -H 'Content-Type: application/json' \
    -d "{\"username\":\"$2\",\"password\":\"$3\"}" >/dev/null ||
    die "login as $2 via port $1"
}
cookie_of() {
  # curl writes session cookies as "#HttpOnly_host ..." — keep those lines
  # (only real "# " comments are dropped) and join into one Cookie header.
  awk '!/^# / && NF >= 7 {printf "%s=%s;", $6, $7}' "$1"
}

# A dead/restarting port-forward makes curl exit 7/52 — never fatal in a
# $(...) substitution (set -e would kill the run silently); empty output
# reaches the following [ … ] || die and reports properly.
http() { curl -s "$@" || true; }

kill_forwards() {
  local pid
  for pid in "${PF_PIDS[@]:-}"; do kill "$pid" 2>/dev/null || true; done
  PF_PIDS=()
  sleep 1 # let the local ports release
}

ensure_forward() { # ensure_forward <pod> <local> — reuse a healthy forward, else start one
  curl -sf -o /dev/null "http://localhost:$2/api/health" && return 0
  sleep 1 # let a forward whose pod died release its local port
  port_forward "pod/$1" "$2"
}

port_forward() { # port_forward <resource> <local> — tracks the pid in the caller shell
  kubectl -n "$NS" port-forward "$1" "$2:8081" >"$WORK/pf-$2.log" 2>&1 &
  PF_PIDS+=($!)
  local i
  for i in $(seq 1 20); do
    curl -sf -o /dev/null "http://localhost:$2/api/health" && return 0
    sleep 0.5
  done
  die "port-forward $1 on :$2 did not come up"
}

ui_pods() {
  # Non-terminating only: `rollout status` reports complete while old pods
  # still drain their grace period — grabbing one of those breaks forwards.
  k get pods -l app.kubernetes.io/component=ui-api -o json |
    jq -r '.items[] | select(.metadata.deletionTimestamp == null) | .metadata.name'
}
rollout_status() { # waits for the CURRENT ReplicaSet — old pods stay Ready mid-rollout
  k rollout status deploy/offtake-ui-api --timeout="${1:-300}s" >/dev/null ||
    die "ui-api rollout did not complete"
}
wait_ui_ready() { # wait_ui_ready <count> <timeout_s>
  local i n ready
  for i in $(seq 1 "$(( $2 / 5 ))"); do
    n=$(k get pods -l app.kubernetes.io/component=ui-api \
      -o jsonpath='{range .items[*]}{.status.containerStatuses[0].ready}{" "}{end}')
    ready=$(awk -v s="$n" 'BEGIN {print gsub(/true/, "x", s)}')
    [ "$ready" -ge "$1" ] && return 0
    sleep 5
  done
  die "expected $1 ready ui-api pods within $2s (saw: $n)"
}

cluster_client() { # cluster_client <src_pod> <url> <path> [body] [cookie] -> JSON on stdout
  kubectl -n "$NS" exec "$1" -- python -c '
import json, sys, time, urllib.request
url, path = sys.argv[1], sys.argv[2]
body = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None
cookie = sys.argv[4] if len(sys.argv) > 4 else ""
headers = {"Content-Type": "application/json"}
if cookie:
    headers["Cookie"] = cookie
t0 = time.time()
req = urllib.request.Request(url + path, data=(body.encode() if body else None), headers=headers)
try:
    r = urllib.request.urlopen(req, timeout=75)
    print(json.dumps({"code": r.status, "dt": round(time.time() - t0, 2),
                      "body": json.loads(r.read()[:8000])}))
except urllib.error.HTTPError as e:
    print(json.dumps({"code": e.code, "dt": round(time.time() - t0, 2)}))
except Exception as e:
    print(json.dumps({"error": str(e), "dt": round(time.time() - t0, 2)}))
' "$2" "$3" "${4:-}" "${5:-}"
}

# --- prerequisites ---------------------------------------------------------
for bin in kind kubectl helm docker curl jq; do
  command -v "$bin" >/dev/null || die "missing tool: $bin"
done
docker image inspect offtake/proxy:0.1.0 offtake/airflow-app:0.1.0 >/dev/null 2>&1 ||
  die "chart images missing — build them per docs/kubernetes.md"

step "render assertions (spec: part of the acceptance)"
sh "$CHART/ci/render-assert.sh" || die "render assertions"

step "clean cluster + fixtures"
kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
kind create cluster --name "$CLUSTER" --wait 120s >/dev/null
kind load docker-image offtake/proxy:0.1.0 offtake/airflow-app:0.1.0 --name "$CLUSTER" >/dev/null
kubectl apply -f "$FIXTURES/" >/dev/null
kubectl -n "$FIXNS" wait --for=condition=complete job/object-store-ensure --timeout=180s >/dev/null
ok "cluster and fixtures ready"

step "install the chart (two ui-api replicas, PDB, surge rollout)"
helm upgrade --install "$RELEASE" "$CHART" -n "$NS" --create-namespace \
  -f "$FIXTURE_VALUES" >/dev/null
rollout_status 300
k get pdb | grep -q '^offtake-ui-api' || die "expected a ui-api PodDisruptionBudget"
ok "two replicas ready, PDB present"

step "readiness gate (task 3.3, run as a setup check — it wipes the store)"
POD_A=$(ui_pods | head -1)
port_forward "pod/$POD_A" 17001
PA=17001
# The kubelet probe is unauthenticated; the probe contract (add-probe-
# readiness-access) answers 200 with a status-only body.
code=$(http -o "$WORK/ready.json" -w '%{http_code}' "http://localhost:$PA/api/health/ready")
[ "$code" = "200" ] || die "healthy unauthenticated readiness should be 200, got $code"
jq -e 'has("status") and (has("checks") | not)' "$WORK/ready.json" >/dev/null ||
  die "unauthenticated readiness must be status-only: $(cat "$WORK/ready.json")"
curl -s "http://localhost:$PA/api/health" | grep -q '"status": *' ||
  die "liveness constant ok"
login "$PA" "$USER_OFFTAKE" "$PASS_OFFTAKE" "$WORK/jarA"
k -n "$FIXNS" scale deploy/object-store --replicas=0 >/dev/null
ready_flip=0
for _ in $(seq 1 30); do
  r=$(k get pods -l app.kubernetes.io/component=ui-api \
    -o jsonpath='{range .items[*]}{.status.containerStatuses[0].ready}{" "}{end}')
  grep -q false <<<"$r" && { ready_flip=1; break; }
  sleep 5
done
[ "$ready_flip" = "1" ] || die "pods did not become not-ready when the store stopped"
restarts=$(k get pod "$POD_A" -o jsonpath='{.status.containerStatuses[0].restartCount}')
[ "$restarts" = "0" ] || die "liveness must keep the pod alive (restarts=$restarts)"
live=$(http -o /dev/null -w '%{http_code}' "http://localhost:$PA/api/health")
[ "$live" = "200" ] || die "liveness during store outage should stay 200, got $live"
ok "store down -> not-ready, liveness 200, no restarts"
# Restore: the fixture store's bucket lives in the pod's emptyDir, so the
# ensure Job must re-run before readiness (and auth) can recover.
k -n "$FIXNS" scale deploy/object-store --replicas=1 >/dev/null
k -n "$FIXNS" delete job object-store-ensure --ignore-not-found >/dev/null
kubectl apply -f "$FIXTURES/" >/dev/null
kubectl -n "$FIXNS" wait --for=condition=complete job/object-store-ensure --timeout=180s >/dev/null
wait_ui_ready 2 240
# The outage wiped the bucket — roles included — and bootstrapAdmins seeds
# only at boot (create_if_absent), so roll the deployment to re-seed.
# rollout_status (not a Ready count) is essential here: the old pods stay
# Ready throughout the roll, so counting readiness would return before any
# new process had booted — and before the roles re-seed ran.
k rollout restart deploy/offtake-ui-api >/dev/null
rollout_status 300
# Old pods (and their port-forwards) linger through the grace period — a
# health check against them would pass, then their forward dies mid-request.
kill_forwards
POD_A=$(ui_pods | head -1)
ensure_forward "$POD_A" 17001
code=$(http -o "$WORK/ready2.json" -w '%{http_code}' "http://localhost:$PA/api/health/ready")
[ "$code" = "200" ] || die "readiness after store restore should be 200, got $code"
jq -e 'has("status") and (has("checks") | not)' "$WORK/ready2.json" >/dev/null ||
  die "unauthenticated readiness after restore must be status-only"
ok "readiness recovers after the store returns (roles re-seeded by boot)"

step "cross-replica state sharing (spec: two replicas serve one state)"
PODS=($(ui_pods)); POD_A=${PODS[0]}; POD_B=${PODS[1]}
ensure_forward "$POD_A" 17001; PA=17001
ensure_forward "$POD_B" 17002; PB=17002
login "$PA" "$USER_OFFTAKE" "$PASS_OFFTAKE" "$WORK/jarA"
# Session established on A authorizes against B.
code=$(http -b "$WORK/jarA" -o /dev/null -w '%{http_code}' "http://localhost:$PB/api/roles")
[ "$code" = "200" ] || die "session from A not authorized on B (HTTP $code)"
ok "session established on one replica authorizes on the other"
# Second admin identity for separation of duties (requester cannot decide).
code=$(http -b "$WORK/jarA" -o /dev/null -w '%{http_code}' -X PUT \
  "http://localhost:$PA/api/roles/$USER_APPROVER" \
  -H 'Content-Type: application/json' -d '{"role":"admin"}')
[ "$code" = "200" ] || die "promoting $USER_APPROVER (HTTP $code)"
# An audited + approval-gated run submitted through A.
RUN=$(http -b "$WORK/jarA" -X POST "http://localhost:$PA/api/jobs/ship/run" \
  -H 'Content-Type: application/json' -d '{}' | jq -r '.run_id // empty')
[ -n "$RUN" ] || die "ship run submission produced no run_id"
# A second run submitted through B (audit appends alternate replicas).
RUN_B=$(http -b "$WORK/jarA" -X POST "http://localhost:$PB/api/jobs/on-demand/run" \
  -H 'Content-Type: application/json' -d '{}' | jq -r '.run_id // empty')
[ -n "$RUN_B" ] || die "on-demand run submission produced no run_id"
# Pending request is visible through B.
pending=""
for _ in $(seq 1 30); do
  pending=$(http -b "$WORK/jarA" "http://localhost:$PB/api/apply-requests?status=pending" |
    jq -r --arg r "$RUN" '[.apply_requests[] | select(.run_id==$r)] | length')
  [ "$pending" = "1" ] && break
  sleep 2
done
[ "$pending" = "1" ] || die "pending approval for $RUN never became visible on B"
# Decide through A with the other identity; observe through B.
login "$PA" "$USER_APPROVER" "$PASS_APPROVER" "$WORK/jarP"
status=$(http -b "$WORK/jarP" -X POST \
  "http://localhost:$PA/api/apply-requests/$RUN/reject" \
  -H 'Content-Type: application/json' -d '{"reason":"ha-acceptance"}' | jq -r '.status // empty')
[ "$status" = "rejected" ] || die "approver decision via A (status=$status)"
observed=$(http -b "$WORK/jarA" "http://localhost:$PB/api/apply-requests?status=all" |
  jq -r --arg r "$RUN" '[.apply_requests[] | select(.run_id==$r) | .status] | first // empty')
[ "$observed" = "rejected" ] || die "decision made via A not observed via B (got '$observed')"
ok "approval decided on A observed on B"
# Audit chain spans both replicas and verifies (non-vacuous).
events=$(http -b "$WORK/jarA" "http://localhost:$PA/api/audit?limit=50" | jq '.events // .audit_events // [] | length')
[ "$events" -ge 3 ] || die "expected >=3 audit events from both replicas, got $events"
k exec "$POD_A" -- offtake audit verify >/dev/null || die "audit verify on A"
k exec "$POD_B" -- offtake audit verify >/dev/null || die "audit verify on B"
ok "audit chain spans both replicas ($events events, verify exit 0)"

step "drain contract: in-flight requests complete across a termination (task 4.2)"
COOKIE=$(cookie_of "$WORK/jarA")
AIP=$(k get pod "$POD_A" -o jsonpath='{.status.podIP}')
# Launch the short audited request first (kubectl exec + python spawn cost
# ~0.3s each; SIGTERM must land while both are already connected), then the
# slow compile, then terminate — with a wide margin around both connects.
cluster_client "$POD_B" "http://$AIP:8081" /api/jobs/on-demand/run \
  '{}' "$COOKIE" >"$WORK/audited.json" 2>"$WORK/audited.err" &
APID=$!
sleep 0.6
cluster_client "$POD_B" "http://$AIP:8081" /api/develop/compile \
  '{"select":"my_first_dbt_model"}' "$COOKIE" >"$WORK/inflight.json" 2>"$WORK/inflight.err" &
CPID=$!
sleep 1.0
T_DEL=$(date +%s)
k delete pod "$POD_A" --grace-period=30 --wait=false >/dev/null
# The remaining replica serves throughout the termination window.
during=""
for _ in $(seq 1 8); do
  c=$(http -o /dev/null -w '%{http_code}' "http://localhost:$PB/api/health")
  during="$during$c "
  sleep 1
done
bad=$(awk '{for (i = 1; i <= NF; i++) if ($i != "200") n++} END {print n + 0}' <<<"$during")
[ "$bad" = "0" ] || die "replica B not serving during drain: $during"
for _ in $(seq 1 40); do
  [ -s "$WORK/inflight.json" ] && [ -s "$WORK/audited.json" ] && break
  sleep 2
done
kill "$CPID" "$APID" 2>/dev/null || true
[ -s "$WORK/inflight.json" ] || die "in-flight compile never completed ($(cat "$WORK/inflight.err"))"
inf_code=$(jq -r '.code // "none"' "$WORK/inflight.json")
inf_dt=$(jq -r '.dt // 0' "$WORK/inflight.json")
[ "$inf_code" = "200" ] || die "in-flight compile completed with $inf_code: $(cat "$WORK/inflight.json")"
awk -v dt="$inf_dt" 'BEGIN {exit !(dt > 1.0)}' ||
  die "compile finished in ${inf_dt}s — it was not in flight at SIGTERM"
[ "$(stat -c %Y "$WORK/inflight.json")" -ge "$T_DEL" ] ||
  die "compile response was written before the termination was issued"
kill "$CPID" "$APID" 2>/dev/null || true
aud_code=$(jq -r '.code // "none"' "$WORK/audited.json")
[ "$aud_code" = "200" ] || die "audited trigger during drain returned $aud_code"
ok "in-flight compile (${inf_dt}s, started before SIGTERM) completed; B served 200 x8"
# After the replacement is up: the audit event is durable and verifies.
wait_ui_ready 2 240
PODS=($(ui_pods))
NEW_A=""; for p in "${PODS[@]}"; do [ "$p" != "$POD_B" ] && NEW_A=$p; done
[ -n "$NEW_A" ] || die "no replacement pod after termination"
k exec "$NEW_A" -- offtake audit verify >/dev/null || die "audit verify after drain"
seen=$(http -b "$WORK/jarA" "http://localhost:$PB/api/audit?limit=50" |
  jq '[.events // .audit_events // [] | .[] | select(.action=="run.trigger")] | length')
[ "${seen:-0}" -ge 1 ] || die "run.trigger audit event not durable after drain (seen=$seen)"
ok "replacement ready, run.trigger event durable, audit verify exit 0"

step "session check against the replacement pod (task 5.2)"
port_forward "pod/$NEW_A" 17003
PN=17003
code=$(http -b "$WORK/jarA" -o /dev/null -w '%{http_code}' "http://localhost:$PN/api/roles")
[ "$code" = "200" ] || die "session not authorized on the replacement pod (HTTP $code)"
ok "session established before termination authorizes on the replacement"

step "disruption budget allows one disruption, then blocks the second (task 5.2)"
NODE=$(kubectl get nodes -o jsonpath='{.items[0].metadata.name}')
eviction_json() { # eviction_json <pod>
  # The Eviction subresource hangs off the core v1 pod resource; the
  # policy/v1 group is only where PodDisruptionBudgets live.
  cat >"$WORK/eviction.json" <<EOF
{"apiVersion":"policy/v1","kind":"Eviction","metadata":{"name":"$1","namespace":"$NS"}}
EOF
}
PODS=($(ui_pods))
[ "${#PODS[@]}" -ge 2 ] || die "need two replicas for the disruption check (saw ${#PODS[@]})"
eviction_json "${PODS[0]}"
kubectl create --raw "/api/v1/namespaces/$NS/pods/${PODS[0]}/eviction" \
  -f "$WORK/eviction.json" >"$WORK/evict.out" 2>"$WORK/evict.err" ||
  die "first ui-api eviction rejected although minAvailable=1 allows one: $(cat "$WORK/evict.err")"
# Immediately: the budget is spent (the evicted pod carries a
# deletionTimestamp and stops counting as healthy) — the survivor holds.
PODS=($(ui_pods))
[ "${#PODS[@]}" -ge 1 ] || die "no surviving replica after the first eviction"
eviction_json "${PODS[0]}"
if kubectl create --raw "/api/v1/namespaces/$NS/pods/${PODS[0]}/eviction" \
    -f "$WORK/eviction.json" >"$WORK/evict.out" 2>"$WORK/evict.err"; then
  die "second eviction allowed — PDB failed to protect the last ready replica"
fi
grep -qi 'disruption budget' "$WORK/evict.err" ||
  die "second eviction rejected for another reason: $(cat "$WORK/evict.err")"
ok "PDB allows exactly one disruption at two replicas and blocks the next"
set +e
DRAIN_OUT=$(kubectl drain "$NODE" --ignore-daemonsets --delete-emptydir-data --force \
  --timeout=45s 2>&1)
DRAIN_RC=$?
set -e
[ "$DRAIN_RC" -ne 0 ] || die "drain succeeded although a second ui-api replica was protected"
grep -qi 'disruption budget' <<<"$DRAIN_OUT" ||
  die "drain failed without citing the disruption budget: $DRAIN_OUT"
k get pods -l app.kubernetes.io/component=ui-api -o name | grep -q pod ||
  die "no ui-api pods left after the stalled drain"
ok "drain stalls at two replicas (PDB blocks the second eviction)"

step "PDB removed at one replica; drain succeeds (task 5.2)"
helm upgrade "$RELEASE" "$CHART" -n "$NS" -f "$FIXTURE_VALUES" \
  --set uiApi.replicaCount=1 >/dev/null
for _ in $(seq 1 60); do
  k get pdb >/dev/null 2>&1 || break
  k get pdb 2>/dev/null | grep -q ui-api || break
  sleep 5
done
if k get pdb 2>/dev/null | grep -q ui-api; then
  die "PDB still rendered at uiApi.replicaCount=1"
fi
ok "single-replica upgrade removes the PDB"
kubectl drain "$NODE" --ignore-daemonsets --delete-emptydir-data --force \
  --timeout=120s >/dev/null || die "drain after scaling to 1"
ok "drain succeeds once the install claims no HA"

step "all acceptance checks passed"
