# Tasks

## 1. Seed core (`artifacts.py`)

- [x] 1.1 Implement `seed_manifest(src_file, root, project, env, force)` in
  `src/offtake/artifacts.py` — structural validation (parseable JSON object
  with `metadata.project_name`), local-root write into `artifact_dir(...)`,
  `s3://` single-object put under `s3_artifact_prefix(...)`, existing-manifest
  refusal unless `force` — with unit tests in `tests/test_artifacts.py`
  covering: valid local seed lands at `<root>/<project>/<env>/manifest.json`,
  unparseable JSON rejected, missing/foreign project name rejected with
  nothing written, overwrite refused without `force` and replaced with it,
  s3-root put (same mocking style as the existing `fetch_manifest` tests).
  Verify: `uv run pytest tests/test_artifacts.py -q`

## 2. CLI subcommand and docs

- [x] 2.1 Add `offtake artifacts seed-state --file <path> [--env prod]
  [--force]` in `src/offtake/cli.py` per design D1–D3 (exit 0 success with
  the written location on stderr, exit 2 on validation/overwrite refusal/
  store errors), with unit tests in `tests/test_cli.py` covering those exit
  codes and the `--env` target key. Verify:
  `uv run pytest tests/test_cli.py -q`
- [x] 2.2 Document the command and the fresh-stack recovery flow where the
  state behavior already lives: `docs/ci.md` (recovery path for the no-prod-
  manifest degradation), `docs/architecture.md` (bootstrap step feeding the
  state flow), and the artifact-recovery acceptance note in `MVP-SCOPE.md`.
  Verify: the documented invocation matches `uv run offtake artifacts
  seed-state --help`

## 3. Pin the spec'd deferral behavior

- [x] 3.1 Ensure a test exists for each `state-management` delta scenario
  describing *existing* behavior — deferred job injects `--state` when the
  local prod manifest exists, degrades to a non-deferred build with a
  warning otherwise, CI default `state:modified+` under `--defer --state`,
  explicit `--select` override, missing-manifest full-build warning,
  s3-store outage → exit 2 — adding only the missing ones to
  `tests/test_cli.py` / `tests/test_airflow_adapter.py` (existing coverage
  counts). Verify: `uv run pytest tests/test_cli.py tests/test_airflow_adapter.py -q`

## 4. Integration check

- [x] 4.1 Run the full gate after the last change and get green:
  `mise run check` (ruff + pytest + pyrefly), plus `uv run offtake --help`
  showing the new `artifacts seed-state` subcommand.

## Workflow follow-up

- Archive the change (`openspec archive`) after the project's review
  requirements are satisfied, syncing `state-management` into
  `openspec/specs/`.
