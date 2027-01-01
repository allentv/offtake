# Proposal

## Why

`openspec/specs/orchestration/spec.md` now contradicts itself: the
pre-existing requirement says validation rejects an invalid job spec
"reporting **every problem found**" (line 11), while the scenario shipped
two changes ago says validation "reports **only the first violation** in
field order, exactly as deploy-time validation does today" (line 185).
`openspec validate --specs` passes 31/31 because it checks format, not
semantic consistency — no gate catches this. Worse, line 185's stated
premise is false: deploy-time validation (`AirflowAdapter.validate`)
already accumulates a `problems` list and joins them. The spec therefore
describes three mutually inconsistent behaviors across the surfaces that
all call `parse_job_spec`.

## What Changes

- `POST /api/jobs/validate` reports every rule violation in the spec, not
  just the first: the 400 `invalid_job_spec` envelope gains an ordered
  `problems` list of `{message, field}` entries. The existing `message` and
  `field` keys are retained as the first problem, so the envelope is
  **additive** — a client written against the current shape keeps working.
- CLI validation prints every violation (one per line, in field order)
  before exiting `2`. Exit codes are unchanged: `0` pass, `1` dbt failure,
  `2` configuration/parse error — CI callers that inspect the exit code are
  unaffected, and stderr text is not a declared contract.
- `parse_job_spec` collects per-rule violations across jobs and fields
  rather than raising on the first. Fatal structural errors (not a mapping,
  unsupported `version`, absent/non-list `jobs`) still raise immediately —
  there is nothing meaningful to iterate.
- Deploy-time validation already accumulates; this change makes every other
  surface match it, so "reporting every problem found" becomes uniformly
  true instead of true only on the deploy path.
- The New job screen shows all field errors at once instead of one per
  submit, removing the N-round-trip fix cycle for a multi-error file.
- The fail-fast scenario in `orchestration` (line 185) is rewritten to
  specify accumulation and drop its false claim that deploy-time validation
  fails fast too.

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `orchestration` — the job-spec validation requirements change reporting
  semantics: "Job specs validate before deployment" gains the ordered
  multi-problem envelope contract it already implies, and the
  fail-fast scenario introduced by `add-job-scaffold` is rewritten to
  specify accumulation.

## Impact

- **Code**: `src/offtake/jobspec.py` (`parse_job_spec` fail-fast → collect;
  `JobSpecError` carries a problem list), `src/offtake/webapi/jobs_routes.py`
  (400 envelope shape + OpenAPI response model), `src/offtake/cli.py`
  (multi-line stderr output), `src/offtake/cli_import.py` and
  `src/offtake/doctor.py` (callers that print/log a single message).
  `src/offtake/orchestrators/airflow_api.py` is the reference behavior and
  needs no logic change.
- **API contract**: `POST /api/jobs/validate` `invalid_job_spec` response
  gains `problems`; `message`/`field` stay as ratified by
  `add-job-scaffold` two commits ago and consumed by
  `web/src/features/jobs/NewJob.tsx` (which is updated to render the list).
- **Frontend**: `NewJob.tsx` renders the problem list instead of one
  message + one field chip.
- **Docs**: `docs/job-spec.md` (validation rules + exit-code table),
  `docs/ui.md` (validate endpoint error rows).
- **Tests**: `tests/test_jobspec.py` asserts first-violation-only today and
  must be rewritten to assert the full ordered set; endpoint tests in
  `tests/test_webapi_validate.py`.
- Unchanged: `spec version: 1`, exit-code contract, YAML syntax errors
  (still one position — the parser reports one mark), and the
  non-accumulating behavior of every non-validation path.
