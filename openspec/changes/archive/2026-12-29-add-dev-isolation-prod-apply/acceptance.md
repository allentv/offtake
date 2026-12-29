# Runtime acceptance evidence — task 5.1

Recorded 2026-12-29 against a booted compose stack (images rebuilt from this
working tree, bucket bootstrapped via `rustfs-init`, prod baseline seeded
with a full `offtake ci build --target prod` + `offtake artifacts push
--env prod`). Every scenario below maps to a requirement in
`specs/dev-isolation/spec.md` or `specs/prod-apply/spec.md`.

## (a) Two developers build concurrently — dev-isolation "isolated workspace"

Commands (run simultaneously, exit codes collected per job):

```bash
docker compose run --rm -e OFFTAKE_DEV_USER=alice runner ci build --project /workspace/project &
docker compose run --rm -e OFFTAKE_DEV_USER=bob   runner ci build --project /workspace/project &
wait   # alice_exit=0 bob_exit=0
```

Observed:

```
alice: Finished 'build' successfully for target 'dev' [4.4s]
bob:   Finished 'build' successfully for target 'dev' [7.5s]
# warehouse before: offtake.duckdb size=274432 mtime=1798517316
# warehouse after:  offtake.duckdb size=274432 mtime=1798517316   ← prod file untouched
volumes/warehouse/dev/alice.duckdb   (own file)
volumes/warehouse/dev/bob.duckdb     (own file)
```

Artifact store (dev manifests retrievable per developer, D7 `dev-<user>` key;
prod baseline absent — nothing leaked toward prod):

```
store keys: offtake_sample/dev-alice/{manifest,run_results}.json
            offtake_sample/dev-bob/{manifest,run_results}.json
dev-alice: schemas=['dbt_alice', 'dbt_test__audit']
dev-bob:   schemas=['dbt_bob', 'dbt_test__audit']
prod baseline present: False
```

No lock errors either way (the pre-fix stack reproduced the exact DuckDB
single-writer failure both builds hit today: `Could not set lock on file
"/workspace/warehouse/offtake.duckdb"`).

## (b) Non-apply prod job rejected — prod-apply "only apply jobs may write prod"

```python
parse_job_spec({"version": 1, "project": "offtake_sample",
                "jobs": [{"name": "legacy_prod_job", "schedule": "0 3 * * *", "target": "prod"}]})
# JobSpecError: job 'legacy_prod_job': target 'prod' requires 'apply: true' — only apply jobs may write prod
AirflowAdapter().validate(spec)   # → ["job 'legacy_prod_job': target 'prod' requires 'apply: true' …"]
AirflowAdapter().deploy(...)      # → raises JobSpecError, API calls made: []
```

No orchestrator state change: the deploy path issued **zero** HTTP requests
(urlopen instrumented to record calls).

## (c) Two/three applies queue FIFO, second sees first's manifest — prod-apply "applies serialize FIFO with last-writer-wins"

Three applies triggered back-to-back (`X`, `Y`, `Z`), task-level intervals
from the Airflow REST API (single slot ⇒ strictly non-overlapping, in
request order; **`X.publish` ends 04:14:44.010, `Y.fetch` starts
04:14:44.412** — the next run's fetch can only claim the slot after the
previous run published):

```
X  fetch 04:14:37.458→37.873   build 04:14:38.546→43.027   publish 04:14:43.625→44.010
Y  fetch 04:14:44.412→44.793   build 04:14:45.481→46.054   publish 04:14:46.563→46.961
Z  fetch 04:14:47.641→48.019   build 04:14:48.722→49.318   publish 04:14:50.523→50.953
```

`Y` and `Z` compared against post-`X` state: their builds log
`The selection criterion 'state:modified+' does not match any enabled nodes`
+ `Nothing to do` (X had just shipped the pending model change — a stale
baseline would have rebuilt it).

## (d) No-change apply succeeds as a no-op — prod-apply "nothing changed"

Same runs: `Y`/`Z` build logs end `Finished 'build' with 2 warnings for
target 'prod' [206ms]` / `[229ms]` — dbt exits 0 on empty selection, tasks
(and publishes) succeed, no node built.

## (e) Failed apply does not wedge the queue — prod-apply "failure then next apply"

Fixture: `not_null` test on a NULL column (parsed by dbt before the
fixture was restored — restoration gated on the build log showing
`Succeeded model`, i.e. parse+compile provably done). `OFFTAKE_JOB_RETRIES=0`
for this run (default `1` retries the task after Airflow's 5-minute
`retry_delay`; the default stack config was restored afterwards).

```
triggered C (broken fixture): ship__20261229T042412205118
triggered D (queues behind C): ship__20261229T042412996934
0.2s  C=running  D=running
1.3s  C=failed   D=running
3.6s  C=failed   D=success
```

C's task states (failed build ⇒ publish **never ran** — last-good manifest kept):

```
fetch_prod_state: success
build: failed            # Failed test not_null_my_first_dbt_model_label … exit code 1
publish_prod_state: upstream_failed
```

D proceeded once C terminated, comparing against prod's *actual* current
state (baseline untouched by the failed apply):

```
D: The selection criterion 'state:modified+' does not match any enabled nodes
   Nothing to do. Finished 'build' with 2 warnings for target 'prod' [232ms]
D tasks: fetch_prod_state=success build=success publish_prod_state=success
```

## (f) Apply runs observable as ordinary runs — prod-apply "observable as ordinary runs"

Run history (`GET /dags/ship/dagRuns`) — distinct apply runs, at most one
executing (intervals in (c) never overlap), `queued` visible while waiting:

```
ship__20261229T042412996934  state=success   (D)
ship__20261229T042412205118  state=failed    (C — recorded failed)
ship__20261229T042246043715  state=success
ship__20261229T042241991453  state=success
ship__20261229T041626906296  state=success
ship__20261229T041623495759  state=success
ship__20261229T041519777593  state=success
ship__20261229T041515775732  state=success
ship__20261229T041436986641  state=success   (Z)
ship__20261229T041436853304  state=success   (Y)
ship__20261229T041436705507  state=success   (X)
ship__20261229T041056832147  state=success   (pre-fix baseline run B)
ship__20261229T041056686975  state=success   (pre-fix baseline run A)
```

Identifiable as applies: DAG `ship` = the spec's `apply: true` job; each run
executes the `fetch_prod_state → build → publish_prod_state` task chain
unique to applies. Trigger-time polling showed `queued` before execution
(`0.2s X=queued Y=queued Z=running`).

## Defects found and fixed during acceptance

1. **First dev build failed** — `volumes/warehouse/dev/` didn't exist and
   DuckDB does not mkdir parents. Fixed: `profiles.ensure_workspace_dir()`
   called by the CLI before spawning dbt (unit tests + re-verified live).
2. **Pool FIFO not guaranteed** (design D4's stated risk, reproduced): run
   B's `fetch` slipped in before run A's `publish`, so B compared against
   the stale baseline. Fixed with D4's documented fallback — explicit
   priority weights `publish(3) > build(2) > fetch(1)` with
   `weight_rule="absolute"` (Airflow's default `downstream` rule would
   invert the chain; `"inplace"` is not a valid 2.10.5 strategy and broke
   DAG import until corrected to `"absolute"`). Live re-verification is the
   timeline in (c).
3. **Acceptance-only observation**: with the stack default
   `OFFTAKE_JOB_RETRIES=1`, a failed apply task retries after the default
   5-minute `retry_delay` and the run can end `success`. Scenario (e) was
   therefore re-run with `OFFTAKE_JOB_RETRIES=0`; the compose default was
   not changed (deployment-level knob).
