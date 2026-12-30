# Tasks

## 1. Listing helper and endpoint

- [x] 1.1 Implement `artifacts.list_environments(root, project)` —
  filesystem scan of `<root>/<project>/` and one
  `list_objects_v2(…, Delimiter="/")` for `s3://` roots, returning per
  environment key: manifest/catalog presence and last-write time; store
  failures raise `ArtifactStoreError`. Unit tests in
  `tests/test_artifacts.py` cover: populated local root, empty store,
  s3 listing (mocked client style), access-denied → error. Verify:
  `uv run pytest tests/test_artifacts.py -q`
- [x] 1.2 Add `GET /api/environments` (inventory + prod bootstrap status +
  deployment context) in `webapi.py`, and pass `OFFTAKE_JOB_RETRIES`
  to the `ui-api` service in `docker-compose.yml` so the displayed retry
  default matches the orchestrator (design D3). Tests in
  `tests/test_webapi_environments.py`: payload shape, prod-manifest
  present/absent fields, store error → standard envelope. Verify:
  `uv run pytest tests/test_webapi_environments.py -q && docker compose config -q`

## 2. Screen and docs

- [x] 2.1 Build `web/src/features/settings/environments/` and register its
  route: inventory table, bootstrap status panel rendering the exact
  `offtake artifacts seed-state` command when prod state is missing,
  deployment context block, and the job → environment matrix joined from
  `GET /api/jobs` — read-only, no mutation controls; vitest tests per spec
  scenarios (seeded/missing/empty/error+retry, apply job marked). Verify:
  `cd web && mise exec -- pnpm test`
- [x] 2.2 Document the screen, endpoint, and the compose env addition in
  `docs/ui.md` (screens + endpoint + env tables). Verify: routes and
  payload match the running API.

## 3. Integration check

- [x] 3.1 Full gate green after the last change: `mise run check` plus the
  web gates (`cd web && mise exec -- pnpm install --frozen-lockfile &&
  mise exec -- pnpm test && mise exec -- pnpm build`).

## Workflow follow-up

- `add-settings-nav` adds the nav entry; archive this change after review.
