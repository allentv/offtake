# Tasks

## 1. Report contract (schemas + `ci report`)

- [ ] 1.1 Add the shared `schemas/` area with `schemas/ci-report.schema.json`
      (schema_version, project, pr nullable, verdict, results with per-node
      unique_id/status/message and counts, selection nullable
      {modified, modified_downstream}, generated_at) — verified by a test
      that validates a golden report document against the schema.
- [ ] 1.2 Implement the report data loader: one origin only (`--from`
      <dir>, default `target/`, or `--run <id>` fetching
      `run_results.json`/`selection.json` via the run-artifact endpoints)
      plus the verdict rule (fail iff any status is fail/error) — verified
      by unit tests covering both origins, null selection, and verdict
      derivation.
- [ ] 1.3 Wire `offtake ci report --format json|markdown` with the exit
      contract (0 whenever produced regardless of verdict; 2 when inputs
      are missing or unparseable, naming the input) — verified by CLI
      tests asserting exit codes for a failed run, absent selection, and
      absent run_results.
- [ ] 1.4 Implement the markdown renderer over the same report dict —
      verified by a parity test asserting the markdown contains exactly
      the JSON document's verdict, counts, failing nodes, and selection
      rows and nothing else.
- [ ] 1.5 Document the report contract in `docs/ci.md` (schema location,
      field list, wrapper usage with `target/ci-run.json`) — verified by
      the documented example being exercised by the tests above.

## 2. CI run API on ui-api

- [ ] 2.1 Add a `body: bytes | None` parameter through `route_request` /
      `_route` so POST routes can read payloads (same shape
      `add-ci-event-ingress` needs — reconcile before applying) — verified
      by a router unit test passing a body to a POST route and a GET route
      without one.
- [ ] 2.2 Implement `POST /api/ci/runs`: validate `v: 1`, positive `pr`,
      command in {run, build}, option fields, base64+gzip+tar source under
      the 50 MiB decoded bound; write `runs/ci/<run_id>/run.json`
      (status queued, schema `offtake_ci_<pr>`, timestamps) + staged
      source; respond 201 `{v, run_id, pr, schema, status}` — verified by
      handler tests for success, unsupported version, invalid payloads,
      oversize body, each asserting the uniform error envelope and that no
      run directory was created on failure.
- [ ] 2.3 Implement `GET /api/ci/runs/{run_id}` returning the versioned
      status payload (states, exit_code null-then-0/1/2, pr, schema,
      queued/started/finished) and 404 envelope for unknown ids — verified
      by handler tests for each state and the 404 path, including a
      run.json written by a worker update.
- [ ] 2.4 Implement `GET /api/ci/topology` reading `<mount>/_ci/
      worker.json` (runner_available = heartbeat fresher than 3× the
      10 s interval, warehouse_reachable from its last probe) — verified
      by handler tests for fresh, stale, and absent heartbeat files.
- [ ] 2.5 Register the new routes through the same guard path the rest of
      `/api/*` uses so machine-identity enforcement (add-machine-credentials,
      scopes `ci:run`) applies automatically — verified by a route-table
      test listing the three paths and their guard/scope mapping.
- [ ] 2.6 Document the endpoints in `docs/ui.md` (endpoint table rows plus
      example payloads) — verified by the example payloads matching the
      handler tests' fixtures.

## 3. Runner worker (delegated execution)

- [ ] 3.1 Implement `offtake ci worker`: poll `runs/ci/` for queued runs,
      claim atomically via `O_CREAT|O_EXCL` on `run.lock`, and refresh
      `<mount>/_ci/worker.json` heartbeat every ~10 s with
      `warehouse_reachable` from a bounded dbt probe re-run at most every
      60 s — verified by unit tests on a temp mount for claim
      single-winner, heartbeat freshness, and probe TTL (probe injectable,
      no real dbt).
- [ ] 3.2 Per claimed run: unpack source into a fresh
      `OFFTAKE_CI_WORKSPACE_ROOT/<run_id>` workspace, export
      `OFFTAKE_CI_SCHEMA=offtake_ci_<pr>`, and invoke the existing
      `ci run`/`ci build` command path with the stack's
      `--profiles-dir` — verified by tests with a mocked dbt asserting
      the exact same selection arguments (`state:modified+ --defer
      --state <prod>`, lint/prepare order, `--skip-lint`, `--select`,
      `--full-refresh`) as a local run of the same inputs.
- [ ] 3.3 Run lifecycle: replace `run.json` atomically through
      running → passed/failed/error with exit_code 0/1/2, stage phase
      logs under the snapshot `logs/task_id=…` layout, write the snapshot
      via `snapshot_run(dag_id="ci", …)`, then delete source and
      workspace — verified by a lifecycle test asserting the terminal
      record, snapshot files (manifest/run_results/selection + logs), and
      that source/workspace are gone.
- [ ] 3.4 End-to-end delegated test: POST create → worker executes →
      status reaches a terminal state → `GET /api/runs/{id}/results`,
      `…/artifacts/{name}`, and `…/blast-radius` serve the snapshot —
      verified by an integration test against a temp artifacts mount with
      mocked dbt.

## 4. Execution modes in the CLI

- [ ] 4.1 Add `--execution local|delegated|auto` (default `auto`) to
      `offtake ci run` and `offtake ci build` with the local path byte-for
      -byte unchanged — verified by the existing CLI tests passing
      unmodified plus a new default-is-auto test.
- [ ] 4.2 Implement the auto probe: bounded single-attempt
      `GET /api/ci/topology` (2 s default), delegate iff 200 with both
      flags true, else local with one stderr line naming the deciding
      condition — verified by probe tests covering ready, timeout,
      non-200, missing fields, and stale-readiness responses, plus a test
      asserting the decision is identical across differing CI-vendor
      environment variables.
- [ ] 4.3 Implement the delegated client path: pack source with the
      documented exclusion set, POST create, poll with bounded transient
      retries, map results to exits 0/1/2 (explicit delegated + stack
      unready or create failure → 2 before/without fallback; persistent
      poll failure → 2), and write `target/ci-run.json` after completion —
      verified by stubbed-HTTP tests for the pass/fail/config parity
      matrix against local runs and for the write/no-write of
      `target/ci-run.json`.
- [ ] 4.4 Document execution modes, the exact auto decision rule, and the
      mode rows in the `docs/ci.md` parity table — verified by running
      each documented invocation form against the stubbed tests'
      fixtures.

## 5. Artifact API transport

- [ ] 5.1 Implement `GET`/`POST /api/artifacts/{project}/{env}/{name}`:
      serve manifest/run_results/catalog JSON with 404 envelope when
      absent; on POST validate JSON object (manifest must carry matching
      `metadata.project_name`, foreign → envelope), persist under D7
      `<root>/<project>/<env>/` — verified by handler tests including
      foreign-manifest rejection, unknown-name 404, and the persisted D7
      path.
- [ ] 5.2 Add `--via store|api` (default store) to `artifacts push`,
      `artifacts seed-state`, and the state fetch in `ci run|build`:
      push uploads to the endpoint; seed GETs first (exists && !force →
      exit 2, nothing written; force → replace and report location);
      state fetch degrades to a full build on 404 and exits 2 on
      transport failure — verified by CLI tests per spec scenario,
      including that `--via store` behavior is unchanged.
- [ ] 5.3 Add `selection.json` to the run-artifact download allowlist —
      verified by a handler test downloading it for a snapshot that
      recorded selection and a 404 for one that did not.
- [ ] 5.4 Document both transports and the new endpoint rows in
      `docs/ci.md` / `docs/ui.md` — verified against the handler and CLI
      tests' fixture payloads.

## 6. Reference wrappers and docs

- [ ] 6.1 Create the GitHub Actions composite template
      `pipelines/github-actions/offtake-ci/action.yml` (inputs: pr,
      execution, project, api-url, token from secrets, skip-lint; steps:
      `offtake ci run` gated on its exit code, `offtake ci report` chained
      through `target/ci-run.json`, markdown report posted as PR comment)
      — verified by parsing the YAML and asserting every flag it uses
      appears in the CLI's implemented `--help` output.
- [ ] 6.2 Add the sketched Buildkite `pipeline.yml` example to
      `docs/ci.md` — verified by shell/YAML-linting the snippet in the
      docs test or a parse check.
- [ ] 6.3 Add the conforming-wrapper checklist (a–f), the self-hosted
      runner capability expectation (local needs dbt + warehouse + state
      access; delegated needs only stack reachability + `OFFTAKE_TOKEN`),
      and the vendor-invisibility/anti-goal note to `docs/ci.md` —
      verified by review against the `ci` spec's checklist requirement
      wording.
- [ ] 6.4 Update `pipelines/reference-ci.sh` and its header comment for
      the execution-mode contract (default auto, `--execution local` for
      the stackless contract) — verified by `bash -n` plus running the
      script's non-PR branch in the sample project.

## 7. Stack wiring

- [ ] 7.1 docker-compose `runner` service: default command
      `["ci", "worker"]` (one-offs still override via
      `docker compose run runner <args>`), plus `OFFTAKE_PROFILES_DIR`
      and `OFFTAKE_CI_WORKSPACE_ROOT` env — verified by
      `docker compose config` rendering the service and a container smoke
      run showing the worker heartbeat file appear.
- [ ] 7.2 docker-compose `ui-api`: artifacts mount read → write and any
      run-staging env, coordinating with `add-ci-event-ingress`'s same
      edit — verified by `docker compose config` and a create-status
      smoke against the running stack.
- [ ] 7.3 Update `docs/architecture.md` (runner role: worker loop for
      delegated CI, still profile-gated) — verified against the compose
      file's actual command.

## 8. Integration verification

- [ ] 8.1 Stack-level acceptance: enable the runner profile, run one
      delegated `ci run` end to end on the sample project, confirm exit
      0/1 parity with the same sources run locally, snapshot endpoints
      serve the results, and `offtake ci report --run … --format
      markdown` renders — verified by the recorded acceptance run.
- [ ] 8.2 Full test suite green and `openspec validate --change
      add-ci-runner-topology --strict` passes — verified by running both.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied.
- Verify the archived result.