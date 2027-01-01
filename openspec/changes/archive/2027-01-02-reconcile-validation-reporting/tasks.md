# Tasks

## 1. Parser accumulation

- [x] 1.1 Add a `Problem(message, field)` record and an ordered `problems` list to `JobSpecError`, with `message` = newline-joined messages and `field`/`line`/`column` still pointing at the first problem, and verify constructing a single-problem error yields byte-identical `str(exc)` and `.field` to today.
- [x] 1.2 Convert `parse_job_spec` from first-raise to collecting per-rule violations in document order (jobs in array order; within a job, rule-check order), keeping fatal structural errors — non-mapping spec, unsupported `version`, absent/non-list `jobs` — raising immediately, and verify a spec with several violations across different jobs reports all of them in that order.
- [x] 1.3 Keep duplicate-name detection scanning every job even when a job produced other errors, and gate each cross-field rule (`prod`/`apply`, `approval_exempt`) on its own inputs being valid, and verify a job with an unknown key plus a bad cron yields two problems and that a non-string `target` never yields a spurious `prod`-requires-`apply` problem.
- [x] 1.4 Rewrite `tests/test_jobspec.py` assertions that pin first-violation-only to the full ordered problem set, and verify single-problem message assertions still pass unchanged alongside the new multi-problem cases.

## 2. Consumers

- [x] 2.1 Extend `_error_payload` in `webapi/jobs_routes.py` so `invalid_job_spec` keeps `message`/`field` from `problems[0]` and adds an ordered `problems` array, update the `JobSpecErrorBody` response model and its OpenAPI description, and verify `tests/test_webapi_validate.py` covers single-violation (unchanged keys + one-entry list) and multi-violation (ordered entries, each with message and field) responses.
- [x] 2.2 Verify the CLI prints every problem one per line and still exits 2 — add a `tests/` case invoking the CLI on a multi-violation spec file and asserting each problem appears on stderr in order with exit code 2.
- [x] 2.3 Verify `offtake doctor` and `offtake import` pre-validation surface all problems rather than the first, adjusting their tests if they pin single-error output.
- [x] 2.4 Verify the deploy path (`AirflowAdapter.validate`/`deploy`) is unchanged in output shape: its existing multi-problem tests pass without modification.

## 3. New job screen

- [x] 3.1 Render `error.problems[]` as one message + field-path row per problem in `web/src/features/jobs/NewJob.tsx` (first entry in the current single-error position), and verify the screen test shows several problems at once after one debounce, with the field chip still clickable/associated per row.
- [x] 3.2 Verify the screen still shows exactly one row when the envelope carries a single problem, so the single-error path renders as before.

## 4. Docs

- [x] 4.1 Update `docs/job-spec.md`'s validation-rules section to state that validation reports every problem in field order, keeping the exit-code table (`0/1/2`) unchanged, and verify `mise run docs-build` passes.
- [x] 4.2 Update `docs/ui.md`'s validate endpoint rows with the ordered `problems` array alongside the retained `message`/`field`, and verify `mise run docs-build` passes.

## 5. Integration checks

- [x] 5.1 Run `uv run ruff check && uv run pytest -q && uv run pyrefly check` and verify 0 errors / all tests pass.
- [x] 5.2 Run `cd web && pnpm test && pnpm build` and verify green (tsc + vite).
- [x] 5.3 Run `openspec validate reconcile-validation-reporting` and `openspec validate --specs`, and verify both pass.
- [x] 5.4 Verify `openspec/specs/orchestration/spec.md` no longer contradicts itself: no remaining scenario claims validation reports only the first violation.

## Workflow follow-up

- On explicit user instruction: `openspec archive reconcile-validation-reporting --yes`,
  then `openspec validate --specs`, commit (impl → docs → archive groups) and
  push with the pre-commit gate green.
