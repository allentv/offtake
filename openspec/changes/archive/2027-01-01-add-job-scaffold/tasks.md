# Tasks

## 1. Job-spec error context (`jobspec.py`)

- [x] 1.1 Add an optional `field` attribute to `JobSpecError` and set it at
      every validation raise site in `parse_job_spec` (`version`,
      `project`, `jobs`, `jobs[i]`, `jobs[i].<key>`), verifying with new
      `tests/test_jobspec.py` cases that each failure carries the expected
      field path **and** that every existing message string and CLI
      exit-code-2 behavior is byte-identical (existing tests pass
      unchanged).
- [x] 1.2 Add a text-level entry point (`parse_job_spec_text(text)`) that
      `yaml.safe_load`s and delegates to `parse_job_spec`, wrapping
      `yaml.YAMLError` with the parser's 1-based line/column on the error,
      verifying with a `tests/test_jobspec.py` case asserting line/column
      for broken YAML and unchanged fail-fast order for a spec violating
      two rules.
- [x] 1.3 Document the error context (field path; line/column for syntax
      errors; messages, strictness, and exit codes unchanged) in the
      Validation rules section of `docs/job-spec.md`, verifying the doc
      renders the new note alongside the existing exit-code table.

## 2. Job templates (`jobspec.py`)

- [x] 2.1 Add `JOB_TEMPLATES` (`nightly`, `manual`, `apply`) as literal
      YAML strings beside the schema, with a non-empty `project`
      placeholder, verifying with a `tests/test_jobspec.py` case that every
      template parses through `parse_job_spec` and that preset content
      matches (nightly: 5-field cron, `apply: false`; manual: no schedule;
      apply: `target: prod` + `apply: true`).

## 3. Control-plane endpoints (`webapi.py`)

- [x] 3.1 Plumb request bodies: `ApiHandler` reads the `Content-Length`
      body (capped) and passes it to `route_request(..., body=None)`,
      verifying with `tests/test_webapi.py` cases that bodyless POSTs
      behave exactly as before and that a body reaches the router intact.
- [x] 3.2 Implement `POST /api/jobs/validate` using
      `parse_job_spec_text`, returning the 200 `valid: true` summary, 400
      `invalid_job_spec` + `field`, 400 `invalid_yaml` + `line`/`column`,
      and 400 `invalid_request` envelopes, verifying with new
      `tests/test_webapi_validate.py` cases for all four outcomes plus a
      side-effect case (repository file mtimes/content unchanged after a
      validate call).
- [x] 3.3 Implement `GET /api/jobs/templates[?preset=…]` from
      `JOB_TEMPLATES`, verifying with `tests/test_webapi_validate.py`
      cases: default returns all three presets, `?preset=` narrows, unknown
      preset returns the 404 envelope, and every returned template
      round-trips through `POST /api/jobs/validate` with `valid: true`.
- [x] 3.4 Add both endpoints to the endpoint table in `docs/ui.md`,
      verifying the table rows match the implemented paths and response
      shapes.

## 4. New job screen (`web/src`)

- [x] 4.1 Extend `web/src/app/api.ts` with an optional JSON request body
      for `apiPost`, verifying with `web/src/app/api.test.ts` cases that
      the body is sent as JSON and error envelopes still parse (existing
      bodyless callers unaffected).
- [x] 4.2 Build the New job screen (preset picker, job fields, client-side
      YAML generator matching `docs/job-spec.md` field order, debounced
      live validation, inline field-level errors, copy block showing the
      last validated text), verifying with a component test asserting:
      invalid input shows the message + field inline without navigation,
      valid input shows the full YAML with a copy control, and no
      save/edit/delete control exists.
- [x] 4.3 Register `/jobs/new` as a static route beside the job-detail
      route with a `New job` crumb and add the New job action to the Jobs
      list, verifying with a router test that `/jobs/new` deep-links to the
      screen (outranking `/jobs/:jobName`), the breadcrumb reads
      Orchestration → Jobs → New job, and `/jobs/<existing-job>` still
      opens job detail.
- [x] 4.4 Add the New job screen row to the screen table in `docs/ui.md`,
      verifying the documented route and data source match the
      implementation.

## 5. Integration checks

- [x] 5.1 Run the full verification gates once — `pytest` (including the
      new validate/templates/error-context cases and the unchanged
      `test_jobspec.py`/`test_webapi*.py` suites) and the web test suite —
      and confirm `openspec validate --change add-job-scaffold` passes.

## Workflow follow-up

- Archive the change after the project's review requirements are
  satisfied.
- Verify the archived result.