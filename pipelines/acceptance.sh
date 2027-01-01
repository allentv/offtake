#!/usr/bin/env bash
# Acceptance runner for MVP-SCOPE §8 (add-verification-reports, design D4).
#
# Walks the six §8 demo-script steps against a running `docker compose` stack
# and emits acceptance-report.md: git SHA, UTC timestamp, a PASS/FAIL/SKIP row
# per step, and curated evidence excerpts. Credentials are never echoed
# (evidence is scrubbed). All dbt/offtake work runs in the runner container —
# the host needs only docker compose, curl, git and python3 (JSON/report
# formatting).
#
# Usage:
#   pipelines/acceptance.sh [--confirm-destructive]
#
#     --confirm-destructive   also run §8 step 5 (delete the persisted prod
#                             artifact state, observe graceful degradation,
#                             restore via `offtake artifacts seed-state`).
#                             Without it the step records SKIP and no
#                             persisted state is touched.
#
# Exit contract:
#   0  every step PASS or SKIP
#   1  at least one step FAILED (report written)
#   2  precondition failed — no report is written (clean tree / runner image /
#      stack reachability)
set -u
cd "$(dirname "$0")/.."

# --- configuration -----------------------------------------------------------

PROXY="${OFFTAKE_ACCEPTANCE_PROXY:-http://localhost:8080}"
REPORT="acceptance-report.md"
PROJECT_CONTAINER="/workspace/project"   # bind mount of examples/sample_project
PROJECT_HOST="examples/sample_project"   # the same mount, on the host
MUTATED_MODEL="examples/sample_project/models/example/my_first_dbt_model.sql"
# Compose-default service credentials (docker-compose.yml) — never echoed.
AIRFLOW_USER="offtake"
AIRFLOW_PASSWORD="${OFFTAKE_AIRFLOW_API_PASSWORD:-offtake}"
API_READY_TIMEOUT_S=300   # fresh stack: first boot runs `airflow db migrate`
TRIGGER_TIMEOUT_S=900     # nightly: deps/parse/build/docs/freshness/snapshot
KNOWN_MANIFEST_CONTAINER="/workspace/warehouse/.acceptance-known-manifest.json"
KNOWN_MANIFEST_HOST="volumes/warehouse/.acceptance-known-manifest.json"

# --- arguments ---------------------------------------------------------------

CONFIRM_DESTRUCTIVE=0
for arg in "$@"; do
  case "$arg" in
    --confirm-destructive) CONFIRM_DESTRUCTIVE=1 ;;
    -h|--help)
      sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "acceptance: unknown argument: $arg (see --help)" >&2
      exit 2
      ;;
  esac
done

# --- helpers -----------------------------------------------------------------

STEP_RESULTS=()
STEP_EVIDENCE=()

record() { # record <1-based step> <PASS|FAIL|SKIP> <evidence>
  STEP_RESULTS[$1]="$2"
  STEP_EVIDENCE[$1]="$3"
}

note() { printf '%s\n' "$*"; }

# Strip credentials from any evidence text before it reaches the report.
scrub() {
  local s="$1"
  s=${s//"$AIRFLOW_PASSWORD"/<redacted>}
  s=${s//offtake-secret/<redacted>}
  printf '%s' "$s"
}

precondition_fail() {
  echo "acceptance: precondition failed: $1" >&2
  exit 2
}

http_code() { # http_code <url> [timeout-s] — 000 when unreachable
  curl -sS -o /dev/null -w '%{http_code}' --max-time "${2:-10}" "$1" 2>/dev/null || true
}

api() { # api <method> <path> [json-body] — authenticated Airflow REST call
  local method="$1" path="$2" body="${3:-}"
  if [ -n "$body" ]; then
    curl -sS -X "$method" -u "${AIRFLOW_USER}:${AIRFLOW_PASSWORD}" \
      -H 'Content-Type: application/json' -d "$body" --max-time 30 \
      "${PROXY}${path}" 2>/dev/null
  else
    curl -sS -X "$method" -u "${AIRFLOW_USER}:${AIRFLOW_PASSWORD}" \
      --max-time 30 "${PROXY}${path}" 2>/dev/null
  fi
}

runner() { # runner <offtake args…> — one-off container, entrypoint `offtake`
  docker compose --profile runner run --rm runner "$@"
}

# Store operations for the s3-backed artifact root, run with the runner
# service's own env (AWS_ENDPOINT_URL, credentials, OFFTAKE_ARTIFACTS_ROOT):
#   list   — print prod-state object keys
#   save   — download the prod manifest beside the mounted warehouse dir
#   delete — remove every prod-state object (destructive step only)
store_op() {
  docker compose --profile runner run --rm -i --entrypoint python runner - "$1" <<'PY'
import os
import re
import sys

import boto3

mode = sys.argv[1]
client = boto3.client("s3")  # env (endpoint + credentials) comes from the service
root = os.environ["OFFTAKE_ARTIFACTS_ROOT"]
bucket = root[len("s3://"):].split("/", 1)[0]
project = re.search(
    r"^name:\s*(\S+)", open("/workspace/project/dbt_project.yml").read(), re.M
).group(1)
prefix = f"{project}/prod/"

if mode == "list":
    resp = client.list_objects_v2(Bucket=bucket, Prefix=prefix)
    for obj in resp.get("Contents", []):
        print(obj["Key"])
elif mode == "save":
    client.download_file(bucket, prefix + "manifest.json", "/workspace/warehouse/.acceptance-known-manifest.json")
    print("saved", prefix + "manifest.json")
elif mode == "delete":
    resp = client.list_objects_v2(Bucket=bucket, Prefix=prefix)
    keys = [o["Key"] for o in resp.get("Contents", [])]
    for i in range(0, len(keys), 1000):
        batch = keys[i:i + 1000]
        client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in batch]})
    print(f"deleted {len(keys)} object(s) under {prefix}")
else:
    sys.exit(f"acceptance: unknown store mode: {mode}")
PY
}

# --- crash safety: always restore anything the script mutated ----------------

MUTATED_FILES=()
ASIDE_DIR=""
cleanup() {
  if ((${#MUTATED_FILES[@]})); then
    git checkout -- "${MUTATED_FILES[@]}" 2>/dev/null || true
  fi
  if [ -n "$ASIDE_DIR" ] && [ -d "$ASIDE_DIR" ]; then
    shopt -s dotglob nullglob
    local parked=("$ASIDE_DIR"/*)
    if ((${#parked[@]})); then
      mv "${parked[@]}" volumes/artifacts/ 2>/dev/null || true
    fi
    shopt -u dotglob nullglob
    rmdir "$ASIDE_DIR" 2>/dev/null || true
  fi
  rm -f "$KNOWN_MANIFEST_HOST"
}
trap cleanup EXIT

# --- preconditions (any failure exits 2, no report) --------------------------

git rev-parse --is-inside-work-tree >/dev/null 2>&1 \
  || precondition_fail "not a git repository (run from a clone of the repo)"
docker image inspect offtake-runner >/dev/null 2>&1 \
  || precondition_fail "runner image missing — build it: docker compose --profile runner build runner"
PROBE="$(http_code "${PROXY}/" 5)"
[ "$PROBE" != "000" ] \
  || precondition_fail "stack unreachable at ${PROXY} — start it: docker compose up -d"
[ -z "$(git status --porcelain --untracked-files=no)" ] \
  || precondition_fail "tracked files are modified — commit or stash first (the mutation step restores via git checkout --)"

# --- step 1: one documented command reaches the UI ---------------------------

note "step 1/6: compose up + rustfs bootstrap + UI reachability"
up_out="$(docker compose up -d 2>&1)"; up_rc=$?
# Documented one-time bootstrap (README quickstart): create the artifact
# bucket if absent — `offtake artifacts ensure` is idempotent, so a stack
# that already has the bucket is unaffected.
boot_out="$(docker compose --profile tools run --rm rustfs-init 2>&1)"; boot_rc=$?
step1=""
if [ "$up_rc" -ne 0 ]; then
  step1="docker compose up -d failed (exit $up_rc): $(printf '%s' "$up_out" | tail -3)"
elif [ "$boot_rc" -ne 0 ]; then
  step1="rustfs-init bootstrap failed (exit $boot_rc): $(printf '%s' "$boot_out" | tail -3)"
else
  deadline=$(( $(date +%s) + API_READY_TIMEOUT_S ))
  code_ui="" code_airflow=""
  while :; do
    code_ui="$(http_code "${PROXY}/" 5)"
    code_airflow="$(http_code "${PROXY}/airflow/" 5)"
    ui_ok=0; af_ok=0
    [ "$code_ui" = "200" ] && ui_ok=1
    { [ "$code_airflow" = "200" ] || [ "$code_airflow" = "302" ] || [ "$code_airflow" = "303" ]; } && af_ok=1
    { [ "$ui_ok" -eq 1 ] && [ "$af_ok" -eq 1 ]; } && break
    [ "$(date +%s)" -ge "$deadline" ] && break
    sleep 3
  done
  if [ "$ui_ok" -eq 1 ] && [ "$af_ok" -eq 1 ]; then
    record 1 PASS "control UI ${PROXY}/ -> ${code_ui}; Airflow UI ${PROXY}/airflow/ -> ${code_airflow}; compose up -d + rustfs-init both exit 0"
  else
    record 1 FAIL "endpoints not ready within ${API_READY_TIMEOUT_S}s: / -> ${code_ui:-000}, /airflow/ -> ${code_airflow:-000}; docker compose up -d exit ${up_rc}"
  fi
fi
[ -n "$step1" ] && record 1 FAIL "$step1"
[ -z "${STEP_RESULTS[1]:-}" ] || true

# --- step 2: trigger the sample nightly job ----------------------------------

note "step 2/6: trigger the nightly job via the Airflow REST API"
health=""
deadline=$(( $(date +%s) + API_READY_TIMEOUT_S ))
while [ "$(date +%s)" -lt "$deadline" ]; do
  health="$(api GET /airflow/api/v1/health)"
  case "$health" in *'"status": "healthy"'*|*'"status":"healthy"'*) break ;; esac
  health=""
  sleep 3
done
if [ -z "$health" ]; then
  record 2 FAIL "Airflow API not healthy within ${API_READY_TIMEOUT_S}s at ${PROXY}/airflow/api/v1/health"
else
  dag_json="$(api GET /airflow/api/v1/dags/nightly)"
  is_paused="$(printf '%s' "$dag_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("is_paused"))' 2>/dev/null)"
  unpause_note=""
  if [ "$is_paused" = "True" ] || [ "$is_paused" = "true" ]; then
    api PATCH /airflow/api/v1/dags/nightly '{"is_paused": false}' >/dev/null
    unpause_note="; unpaused DAG first (paused by default)"
  fi
  trig_json="$(api POST /airflow/api/v1/dags/nightly/dagRuns '{"conf": {}}')"
  run_id="$(printf '%s' "$trig_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("dag_run_id",""))' 2>/dev/null)"
  if [ -z "$run_id" ]; then
    record 2 FAIL "trigger rejected: $(scrub "$(printf '%s' "$trig_json" | head -c 400)")"
  else
    state=""
    deadline=$(( $(date +%s) + TRIGGER_TIMEOUT_S ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
      run_json="$(api GET "/airflow/api/v1/dags/nightly/dagRuns/${run_id}")"
      # Single-run GETs return the DagRun flat (collections use an envelope) —
      # accept both shapes.
      state="$(printf '%s' "$run_json" | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d.get("dag_run",d); print(d.get("state",""))' 2>/dev/null)"
      { [ "$state" = "success" ] || [ "$state" = "failed" ]; } && break
      sleep 5
    done
    ti_json="$(api GET "/airflow/api/v1/dags/nightly/dagRuns/${run_id}/taskInstances?limit=100")"
    tasks="$(printf '%s' "$ti_json" | python3 -c '
import json, sys
tis = json.load(sys.stdin).get("task_instances", [])
print(", ".join("{}={}".format(t["task_id"], t["state"]) for t in sorted(tis, key=lambda t: t["task_id"])))
' 2>/dev/null)"
    if [ "$state" = "success" ]; then
      record 2 PASS "dag_run_id=${run_id} state=success${unpause_note}; tasks: ${tasks}"
    else
      record 2 FAIL "dag_run_id=${run_id} state=${state:-timeout after ${TRIGGER_TIMEOUT_S}s}${unpause_note}; tasks: ${tasks}"
    fi
  fi
fi

# --- step 3: the docs site serves the sample project -------------------------

note "step 3/6: docs site serves the sample project"
docs_json="$(curl -sS --max-time 20 "${PROXY}/docs/manifest.json" 2>/dev/null)"
docs_summary="$(printf '%s' "$docs_json" | python3 -c '
import json, sys
m = json.load(sys.stdin)
nodes = m["nodes"]
models = sorted(n["name"] for n in nodes.values() if n["resource_type"] == "model")
tests = [n for n in nodes.values() if n["resource_type"] == "test"]
edges = sum(1 for n in nodes.values() if n.get("depends_on", {}).get("nodes"))
project = m["metadata"]["project_name"]
if project != "offtake_sample":
    sys.exit("unexpected project: " + project)
if len(models) < 3 or not tests or not edges:
    sys.exit("missing content: models={} tests={} edges={}".format(len(models), len(tests), edges))
print("project=offtake_sample models={} tests={} lineage_edges={}".format(models, len(tests), edges))
' 2>&1)"
if [ $? -eq 0 ]; then
  record 3 PASS "GET ${PROXY}/docs/manifest.json: ${docs_summary}"
else
  record 3 FAIL "GET ${PROXY}/docs/manifest.json: $(scrub "$(printf '%s' "$docs_summary" | head -c 400)")"
fi

# --- step 4: documented CI commands — state selection + failing test ----------

note "step 4/6: ci prepare/build — state:modified+ selection and exit 1"
prep_out="$(runner ci prepare --project "$PROJECT_CONTAINER" 2>&1)"; prep_rc=$?
if [ "$prep_rc" -ne 0 ]; then
  record 4 FAIL "offtake ci prepare exited ${prep_rc}: $(scrub "$(printf '%s' "$prep_out" | tail -5)")"
else
  # Baseline state for a deterministic state diff (documented fresh-stack
  # recovery, docs/ci.md): seed --force from the pre-mutation parse.
  seed_out="$(runner artifacts seed-state --project "$PROJECT_CONTAINER" \
    --file "${PROJECT_CONTAINER}/target/manifest.json" --force 2>&1)"; seed_rc=$?
  if [ "$seed_rc" -ne 0 ]; then
    record 4 FAIL "artifacts seed-state exited ${seed_rc}: $(scrub "$(printf '%s' "$seed_out" | tail -5)")"
  else
    # §8.4: edit a model — duplicate id so the builtin unique test fails.
    MUTATED_FILES=("$MUTATED_MODEL")
    cat > "$MUTATED_MODEL" <<'SQL'
select
    1 as id,
    'offtake' as label
union all
select
    1 as id,
    'acceptance duplicate row' as label
SQL
    build_out="$(runner ci build --project "$PROJECT_CONTAINER" 2>&1)"; build_rc=$?
    # The assertion runs on the host — read the bind mount, not the
    # container path.
    sel_summary="$(python3 - "${PROJECT_HOST}/target/selection.json" <<'PY'
import json
import sys

path = sys.argv[1]
try:
    sel = json.load(open(path))
except (OSError, ValueError) as exc:
    sys.exit(f"selection.json unreadable: {exc}")
modified = set(sel.get("modified", []))
downstream = set(sel.get("modified_downstream", []))
selected = modified | downstream
mutated = "model.offtake_sample.my_first_dbt_model"
if not selected:
    sys.exit("selection empty — state comparison did not record the mutation")
if mutated not in modified:
    sys.exit(f"mutated model not in state:modified: {sorted(modified)}")
if "model.offtake_sample.my_second_dbt_model" not in downstream:
    sys.exit(f"child model missing from state:modified+: {sorted(downstream)}")
allowed = ("my_first_dbt_model", "my_second_dbt_model", "executive_dashboard")
leaked = sorted(n for n in selected if not any(a in n for a in allowed))
if leaked:
    sys.exit(f"selection beyond the mutated node and its children: {leaked}")
print(f"modified={sorted(modified)} downstream={sorted(downstream)} (bounded to mutated node + children)")
PY
)"; sel_rc=$?
    # Restore immediately after the build, whatever its outcome.
    git checkout -- "$MUTATED_MODEL" && MUTATED_FILES=()
    degraded=""
    case "$build_out" in
      *"state comparison unavailable"*) degraded="UNEXPECTED degradation warning on a state build" ;;
    esac
    if [ "$build_rc" -ne 1 ]; then
      record 4 FAIL "ci build with failing unique test: exit ${build_rc} (expected 1); selection: ${sel_summary:-n/a}; $(scrub "$(printf '%s' "$build_out" | tail -5)")"
    elif [ "$sel_rc" -ne 0 ]; then
      record 4 FAIL "selection assertion failed: $(printf '%s' "$sel_summary" | head -c 400)"
    elif [ -n "$degraded" ]; then
      record 4 FAIL "$degraded"
    else
      record 4 PASS "ci prepare exit 0; ci build exit 1 on the injected duplicate id (unique test); ${sel_summary}"
    fi
  fi
fi

# --- step 5: artifact-state deletion + documented recovery (destructive) ------

note "step 5/6: artifact-state recovery (destructive)"
if [ "$CONFIRM_DESTRUCTIVE" -ne 1 ]; then
  record 5 SKIP "destructive step not confirmed — re-run with --confirm-destructive to exercise §8.5 (persisted state untouched)"
else
  save_out="$(store_op save 2>&1)"; save_rc=$?
  if [ "$save_rc" -ne 0 ] || [ ! -s "$KNOWN_MANIFEST_HOST" ]; then
    record 5 FAIL "could not save the prod manifest for recovery: $(scrub "$(printf '%s' "$save_out" | tail -3)")"
  else
    # Park local artifact-volume contents (restored even on crash).
    shopt -s dotglob nullglob
    mkdir -p volumes/artifacts
    ASIDE_DIR="$(mktemp -d "$PWD/volumes/.acceptance-aside.XXXXXX")"
    parked=(volumes/artifacts/*)
    moved=0
    if ((${#parked[@]})); then
      mv "${parked[@]}" "$ASIDE_DIR/"
      moved=${#parked[@]}
    fi
    shopt -u dotglob nullglob
    del_out="$(store_op delete 2>&1)"; del_rc=$?

    # 1) state gone → graceful degradation: warning + full build, exit 0.
    deg_out="$(runner ci build --project "$PROJECT_CONTAINER" 2>&1)"; deg_rc=$?
    case "$deg_out" in
      *"state comparison unavailable"*) degraded="warning observed" ;;
      *) degraded="NO degradation warning in output" ;;
    esac

    # 2) put the local volume contents back, then seed the documented recovery.
    shopt -s dotglob nullglob
    back=("$ASIDE_DIR"/*)
    if ((${#back[@]})); then
      mv "${back[@]}" volumes/artifacts/
    fi
    shopt -u dotglob nullglob
    rmdir "$ASIDE_DIR" 2>/dev/null || true
    ASIDE_DIR=""

    seed2_out="$(runner artifacts seed-state --project "$PROJECT_CONTAINER" \
      --file "$KNOWN_MANIFEST_CONTAINER" 2>&1)"; seed2_rc=$?

    # 3) slim CI restored: state-based build, no degradation warning.
    slim_out="$(runner ci build --project "$PROJECT_CONTAINER" 2>&1)"; slim_rc=$?
    case "$slim_out" in
      *"state comparison unavailable"*) slim="STILL degraded after seed-state" ;;
      *) slim="state-based build active (no degradation warning)" ;;
    esac
    restored="$(store_op list 2>&1)"

    if [ "$del_rc" -ne 0 ]; then
      record 5 FAIL "deleting prod state failed: $(scrub "$(printf '%s' "$del_out" | tail -3)")"
    elif [ "$deg_rc" -ne 0 ]; then
      record 5 FAIL "degraded build after deletion exited ${deg_rc} (expected 0 full build); ${degraded}"
    elif [ "$degraded" != "warning observed" ]; then
      record 5 FAIL "after deletion: ${degraded} (expected the state-comparison warning)"
    elif [ "$seed2_rc" -ne 0 ]; then
      record 5 FAIL "artifacts seed-state recovery exited ${seed2_rc}: $(scrub "$(printf '%s' "$seed2_out" | tail -3)")"
    elif [ "$slim_rc" -ne 0 ] || [ "$slim" != "state-based build active (no degradation warning)" ]; then
      record 5 FAIL "post-seed build exited ${slim_rc}; ${slim}"
    elif ! printf '%s' "$restored" | grep -q "manifest.json"; then
      record 5 FAIL "prod state not visible in the store after seed-state: $(scrub "$(printf '%s' "$restored" | head -3)")"
    else
      record 5 PASS "parked ${moved} local file(s); $(printf '%s' "$del_out" | tr -d '\n'); degraded build exit 0 with warning; seed-state restored $(printf '%s' "$seed2_out" | tr -d '\n' | head -c 200); slim build exit 0; ${slim}"
    fi
    rm -f "$KNOWN_MANIFEST_HOST"
  fi
fi

# --- step 6: dbt-oss only inside the runner ----------------------------------

note "step 6/6: dbt --version shows the OSS distribution"
ver_out="$(docker compose --profile runner run --rm --entrypoint dbt runner --version 2>&1)"
ver_line="$(printf '%s' "$ver_out" | grep -E '^dbt-oss [0-9]' | head -1)"
if [ -n "$ver_line" ] && ! printf '%s' "$ver_out" | grep -qiE 'dbt (cloud|ee)'; then
  record 6 PASS "runner container: ${ver_line}"
else
  record 6 FAIL "unexpected dbt --version output in runner: $(printf '%s' "$ver_out" | head -5 | tr '\n' ' ')"
fi

# --- report ------------------------------------------------------------------

sha="$(git rev-parse HEAD)"
utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
failed=0
{
  echo "# Offtake acceptance report"
  echo
  echo "MVP-SCOPE §8 acceptance run — generated by \`pipelines/acceptance.sh\`."
  echo
  echo "- **Git SHA:** \`${sha}\`"
  echo "- **UTC timestamp:** ${utc}"
  echo "- **Stack:** docker compose, single entrypoint \`${PROXY}\`"
  echo "- **Destructive step (§8.5):** $([ "$CONFIRM_DESTRUCTIVE" -eq 1 ] && echo "confirmed via \`--confirm-destructive\`" || echo "not confirmed — recorded SKIP")"
  echo
  echo "| # | §8 step | Result |"
  echo "|---|---------|--------|"
  titles=(
    "Clone, one documented command, reach the UI"
    "Trigger the sample nightly job and watch it succeed"
    "Docs site shows the sample models, lineage and tests"
    "Edit a model: state:modified+ selection + exit 1 on test failure"
    "Artifact-state deletion + non-destructive recovery"
    "No proprietary dbt: \`dbt --version\` shows OSS"
  )
  for i in 1 2 3 4 5 6; do
    result="${STEP_RESULTS[$i]:-FAIL}"
    [ "$result" = "FAIL" ] && failed=1
    echo "| $i | ${titles[$((i-1))]} | ${result} |"
  done
  echo
  echo "## Evidence"
  for i in 1 2 3 4 5 6; do
    echo
    echo "### Step $i — ${titles[$((i-1))]}: ${STEP_RESULTS[$i]:-FAIL}"
    echo
    echo '```'
    printf '%s\n' "$(scrub "${STEP_EVIDENCE[$i]:-<no evidence>}")"
    echo '```'
  done
} > "$REPORT"

note ""
note "report written: ${REPORT} (git ${sha:0:12}, ${utc})"
if [ "$failed" -eq 1 ]; then
  note "RESULT: FAIL — at least one step failed"
  exit 1
fi
note "RESULT: PASS — every step PASS or SKIP"
exit 0
