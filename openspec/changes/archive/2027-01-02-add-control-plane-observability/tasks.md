# Tasks

## 1. Metrics registry (design D3)

- [x] 1.1 Create `src/offtake/metrics.py`: thread-safe counter/gauge
      registry with a fixed set of metric families and a Prometheus text
      renderer (`# HELP`/`# TYPE`, alert-worthy marker in the HELP line of
      the five alert-worthy families) — verify with unit tests asserting
      the exact exposition output, including HELP markers, for populated
      and empty registries.
- [x] 1.2 Add unit tests proving label cardinality stays bounded (no run id,
      username, or raw path can appear as a label value; unknown label keys
      are rejected) — verify the tests fail when a raw path is passed
      through.

## 2. Seam counters (spec: "Metrics reflect the operational failure signals")

- [x] 2.1 Increment the `store_unavailable` counter in the
      `ArtifactStoreError` handler (`src/offtake/webapi/app.py:95`) — verify
      with a test that a raising store read still returns the 503
      `store_unavailable` envelope and bumps the counter.
- [x] 2.2 Increment the login-throttle counter at both 429 raises
      (`src/offtake/webapi/auth.py:41` and `:79`) — verify with tests that
      the 429 `throttled` responses bump the counter and that a successful
      login does not.
- [x] 2.3 Increment the audit-write-failure counter in the failure branches
      of `audit.emit` (`src/offtake/audit.py:155-165`) without changing its
      never-raises contract — verify with a test that a failing audit store
      both bumps the counter and lets the originating request complete
      normally.
- [x] 2.4 Wrap the develop semaphore acquire/release with an in-flight
      counter and count the timeout raises (`src/offtake/develop.py:159-194`
      and the `ApiError(504, "execution_timeout", ...)` sites) — verify with
      tests that in-flight returns to zero after success and timeout paths,
      and that each 504 bumps the timeout counter.
- [x] 2.5 Add HTTP request counting to the existing http middleware
      (`src/offtake/webapi/app.py:146`) labeled by method, status, and
      route template (`request.scope["route"].path`) — verify with a test
      that two different run ids on the same route produce one bounded
      label value.
- [x] 2.6 Verify group 2 with `uv run pytest tests -k "metrics or throttle
      or audit or develop"` (targeted subset, not the full gate).

## 3. Readiness endpoint (spec: "Readiness checks the control plane's dependencies")

- [x] 3.1 Create `src/offtake/webapi/observability_routes.py` with `GET /api/health/ready`: three probes — artifact store reachability
      from `OFFTAKE_ARTIFACTS_ROOT` (filesystem stat or S3 head via the
      `artifacts` helpers), audit store open+query at `OFFTAKE_AUDIT_DB`,
      Airflow reachability via the existing `airflow_api` client (10 s
      timeout) — plus response models co-located in this module (500-line
      budget keeps them out of `models.py`) — verify with tests covering
      all four spec scenarios: all-healthy 200 `ok`, store down 503
      `unavailable`, audit down 503 `unavailable`, Airflow down 200
      `degraded`, each naming the failing check.
- [x] 3.2 Register the router in `create_app` and leave `PUBLIC_PATHS` and
      the permission map untouched (fail-closed admin default) — verify
      with tests that an unauthenticated `/api/health/ready` is rejected by
      the guard with no dependency detail, that unauthenticated
      `/api/metrics` is likewise rejected, and that unauthenticated
      `GET /api/health` still returns constant success while dependencies
      are down (existing health/doctor tests unchanged).
- [x] 3.3 Store each readiness evaluation as the latest per-dependency
      result for the metrics output — verify with a test that after a
      readiness call, `/api/metrics` shows the evaluated check results and
      that `/api/metrics` itself performs no dependency probes.

## 4. Metrics endpoint (spec: "The metrics endpoint serves Prometheus exposition")

- [x] 4.1 Serve `GET /api/metrics` from the registry with
      `text/plain; version=0.0.4` content type — verify with tests that an
      authenticated scrape returns 200 with `# HELP`/`# TYPE` for every
      family and that the OpenAPI document includes both new routes
      (`GET /api/openapi.json` coverage, api-docs spec).

## 5. Documentation

- [x] 5.1 Add a `docs/observability.md` page (linked from the docs nav
      index) documenting liveness vs readiness, how to authenticate a
      scrape with a machine-identity bearer token, the full metric table,
      and the alert-worthy classification with suggested alert rules
      (store unreachable, readiness failing, approval age threshold, audit
      write failure, develop timeout storm) — verify with
      `mise run docs-build` (dead-link gate) and by following the
      documented scrape steps against a running stack.

## 6. Integration checks

- [x] 6.1 Run the full gate `mise run check` (ruff, pytest, pyrefly) and
      confirm zero errors, including the 500-line file budget test for the
      two new modules.

## Workflow follow-up

- On explicit user instruction: mark tasks complete, run
  `openspec validate add-control-plane-observability --strict` and
  `openspec validate --specs`, archive the change, and commit.
