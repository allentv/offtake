# Tasks

## 1. Policy and dependencies

- [x] 1.1 Amend the `AGENTS.md` Conventions stdlib-first rule to a closed
  approved runtime list (existing deps + `fastapi`, `uvicorn`,
  `pydantic`, `fastmcp`) and pin the new packages in `pyproject.toml`;
  verify `uv sync --group dev && uv run python -c "import fastapi, pydantic, fastmcp, uvicorn"`
  succeeds and `uv run ruff check` stays clean.
- [x] 1.2 Ship the pinned dependencies in the `runner/Dockerfile` image
  (the ui-api build) and verify `docker compose build ui-api` completes.

## 2. Characterization harness (against the current implementation)

- [x] 2.1 Add a characterization matrix test that records
  route × failure-mode → (status, envelope) for every failure class the
  specs pin (401/403/404/405/400 body-validation/503 `store_unavailable`,
  plus `{"detail"`-shape exclusion) and verify it passes against the
  **current** stdlib implementation — this file is the port's golden
  replay.
- [x] 2.2 Extend the matrix with the guard-order cases (bearer present
  must never fall back to session; device signature must never fall back
  to cookie; exempt paths stay public) and verify the matrix covers every
  envelope/guard scenario in the `login`, `authorization`,
  `machine-identity`, and `dev-proxy` specs — coverage asserted by a
  comment mapping each spec scenario to its matrix row.

## 3. Cutover to FastAPI (call sites unchanged — design D8)

- [x] 3.1 Build the FastAPI app factory: Pydantic `ErrorEnvelope` +
  exception handlers overriding FastAPI/`RequestValidationError`/404/405
  defaults to the existing envelope codes, and reimplement
  `route_request` over in-process ASGI with seam mapping; verify with an
  invariant test (no error body ever contains `detail`) plus
  health/version smoke rows of the characterization matrix.
- [x] 3.2 Port the auth layer: single ordered auth dependency
  (bearer → device signature → session → permission, fail-closed
  undeclared ⇒ admin) and the auth-family routes; verify
  `tests/test_webapi_auth.py test_webapi_bearer.py test_webapi_device_guard.py test_webapi_rbac.py test_rbac_properties.py test_rbac_coverage.py`
  pass unchanged through the facade.
- [x] 3.3 Port the read/runs routers (jobs, runs, results, artifacts,
  blast-radius, freshness, lineage, catalog, environments, approvals
  overlay); verify `tests/test_webapi_snapshots.py test_webapi_lineage.py test_webapi_catalog.py test_webapi_runs.py test_webapi_run_overlay.py test_webapi_environments.py test_webapi_approvals.py test_contract_properties.py`
  pass unchanged.
- [x] 3.4 Port the remaining routers (CI staging/status/topology, D7
  artifact transport, audit, roles, credentials, workload-token, alerts,
  device requests); verify `tests/test_webapi_ci.py test_webapi_artifacts_api.py test_webapi_audit.py test_webapi_credentials.py test_workload_token.py test_webapi_alerts.py test_webapi_devices.py test_dev_proxy_e2e.py test_worker_e2e.py`
  pass unchanged.
- [x] 3.5 Replace `server.py`'s `ThreadingHTTPServer` with a programmatic
  uvicorn launcher preserving `python -m offtake.webapi` (port 8081, one
  worker); verify `uv run python -c "import offtake.webapi.__main__"`
  exits 0 without starting a server and a boot smoke (`timeout 5 uv run
  python -m offtake.webapi` + `curl localhost:8081/api/health`) returns
  `{"status": "ok"}`.

## 4. Generated API documentation (`api-docs` spec)

- [x] 4.1 Attach Pydantic request/response models to every routed
  endpoint so the OpenAPI document carries request and response shapes
  for the full surface; verify `GET /api/openapi.json` (in-process)
  lists every route from the permission table with a response schema —
  parity test route-table ⇔ document.
- [x] 4.2 Serve the document at `GET /api/openapi.json` and the
  interactive page at `GET /api/docs` from local assets (no external
  fetches); verify all four `api-docs` spec scenarios pass (document
  covers core endpoints, validation matches schema, page renders,
  `/api/docs` routes through the proxy path namespace with
  `/openapi.json`/`/docs` responses containing no configured secret).
- [x] 4.3 Update `docs/ui.md` (endpoint table gains the two docs routes;
  note the generated document as the source of truth) and
  `docs/architecture.md` (ui-api component row: FastAPI + uvicorn);
  verify the documented paths match the running routes via the 4.1
  parity test.

## 5. Integration check

- [x] 5.1 Full gate green after the last change: `mise run check` plus
  `docker compose config -q`; the characterization matrix (2.1/2.2) and
  the complete pre-existing `test_webapi_*` suite must pass against the
  ported stack with zero assertion edits.

## Workflow follow-up

- Amend `add-mcp-server` design D5 (hand-rolled MCP → FastMCP) via the
  update-change workflow before that change is applied.
- Archive this change after the project's review requirements are
  satisfied, then verify the archived result.
