# Design

## Context

- `src/offtake/webapi.py` routes everything through the pure function
  `route_request(method, target, jobs_file, mount) -> (status, json)`;
  `ApiHandler` adapts HTTP and **never reads request bodies** — `do_POST`
  dispatches on the path alone (all existing POSTs are bodyless). The
  uniform error envelope is `{"error": {"code", "message"}}` with codes
  `not_found` / `method_not_allowed` / `internal_error` / `upstream_error`;
  a `JobSpecError` today surfaces as a 500 `internal_error` (spec file
  unavailable for *other* endpoints — a user-supplied bad spec must not
  inherit that).
- `src/offtake/jobspec.py`: `JobSpecError(ValueError)` carries only a
  message. Messages already embed context — `jobs[i]: …` or `job 'name':
  …` — but as text, not structured data; there is **no** position info
  anywhere. `parse_job_spec` receives a parsed object (no line numbers),
  while `yaml.safe_load` syntax failures (`yaml.YAMLError`) do expose
  1-based line/column via parser marks. Validation is fail-fast (first
  error raises); CLI exit codes are `0/1/2` (config errors → 2).
- Web SPA (`web/src/app/router.tsx`): routes nest under an
  `orchestration` area handle; job detail is `/jobs/:jobName`.
  `apiPost` in `web/src/app/api.ts` sends no body.
- See proposal.md for motivation; specs/orchestration/spec.md delta for
  the required behavior.

## Goals / Non-Goals

**Goals:**

- Give the UI a side-effect-free validate call and version-1 templates
  that can never drift from the schema.
- Surface *structured* error context (field path always; line/column for
  YAML syntax errors) without touching messages, strictness, or exit codes.
- Ship the `/jobs/new` screen with zero changes to navigation or
  existing screens' contracts.

**Non-Goals:**

- Accumulating all validation errors in one pass (fail-fast stays).
- Line numbers for *semantic* errors — that would require tracking YAML
  node marks through `parse_job_spec`; the spec deliberately requires
  field paths only there, line/column only for syntax errors where the
  parser already provides them.
- Server-side writes, job editing, scheduling UI, spec `version` bump,
  Airflow/adapter changes, app-shell nav changes (the screen joins the
  existing Orchestration → Jobs hierarchy).

## Decisions

**D1 — Validate endpoint: 400 + extended envelope, three codes.**
`POST /api/jobs/validate` returns 200 `{"valid": true, "version",
"project", "jobs": [{name, schedule, target, apply}…]}` on success; 400
with `invalid_job_spec` (+ `field`), `invalid_yaml` (+ `line`, `column`),
or `invalid_request` (bad JSON / missing string `yaml`) on failure. The
`field`/`line`/`column` keys are **additive and optional** — clients that
only read `code`/`message` are unaffected, so the uniform envelope stays
intact. 400 (not 422): the body itself is malformed input to this
endpoint. Alternatives considered: reusing the 500 `JobSpecError` path
(rejected — a user's typo is not an internal error); one `invalid_spec`
code (rejected — syntax vs. semantic failures drive different UI hints).

**D2 — Error context lives on `JobSpecError`, not in message parsing.**
Give `JobSpecError` an optional `field: str | None` attribute set at each
raise site in `parse_job_spec` (paths already mirror the message prefixes:
`jobs[0]`, `jobs[0].schedule`, `jobs[1].target`, top-level `version`,
`project`, `jobs`). `load_job_spec` (and the validate handler) catch
`yaml.YAMLError` and attach 1-based `line`/`column` from the parser mark
before wrapping. Messages are byte-for-byte unchanged → CLI output, exit
code 2, and fail-fast order are untouched (webapi maps the new structured
error to 400 inside the validate handler only; other routes keep their
current 500 envelope). Alternative rejected: inferring the field by
regexing the message in `webapi.py` (fragile, couples API to wording).

**D3 — Templates are data in `jobspec.py`, served by `webapi.py`.**
A `JOB_TEMPLATES` mapping (`nightly`, `manual`, `apply`) of literal YAML
strings lives beside the schema it must satisfy, with `project:
your_project` as a non-empty placeholder so every template passes
`parse_job_spec` as returned. `GET /api/jobs/templates` responds
`{"presets": {…}}` (the requested subset); unknown `preset` → 404
`not_found` envelope, matching how unknown job/artifact names are already
rejected. A test parses every template through `parse_job_spec` and pins
preset content (nightly: 5-field cron, no apply; apply: `target: prod` +
`apply: true`), so schema edits break CI until templates are updated.
Alternative rejected: rendering templates from `JobSpec` defaults at
runtime (more code than three literals; drift is already caught by the
test).

**D4 — Request bodies reach `route_request` as a raw string.**
`ApiHandler` reads exactly `Content-Length` bytes (capped, e.g. 1 MiB →
413-style 400) and passes them to `route_request(..., body: str | None =
None)`; the validate handler does `json.loads` itself. Keeps
`route_request` pure and in-process testable exactly as today — existing
tests pass only `target`. The web client's `apiPost` gains an optional
body argument; current callers are unaffected.

**D5 — Screen registers as a static route beside the job-detail route.**
`/jobs/new` is added as a sibling of `jobDetailRoutes` under the `/jobs`
parent with a `New job` crumb; react-router ranks static segments above
`/jobs/:jobName`, so it wins the match — no existing route or nav changes.
YAML is generated client-side from form state (one generator function,
field order matching `docs/job-spec.md`), debounced (~300 ms) through
`POST /api/jobs/validate`; the copy block shows exactly the last
validated text. The Jobs list gains a "New job" button that routes to
`/jobs/new`.

## Risks / Trade-offs

- [Envelope growth beyond `code`/`message`] → keys are optional and
  additive; existing envelope scenarios in other capabilities only assert
  `code`/`message` presence.
- [A job literally named `new` becomes unreachable via `/jobs/new` deep
  link] → accepted: `new` stays a valid job name (CI/CLI unaffected);
  UI-only shadowing, same class of trade-off as any static-over-dynamic
  route.
- [Main orchestration spec says validation reports "every problem
  found" while the code has always fail-fasted] → pre-existing mismatch,
  out of scope; this change pins the *unchanged* fail-fast behavior
  explicitly rather than silently contradicting it — flag for a separate
  spec-reconciliation change.
- [Templates drift from schema] → parse-every-template test (D3).
- [User-supplied YAML as parse input] → `yaml.safe_load` only (no object
  construction), body size cap (D4), zero filesystem/orchestrator calls in
  the handler (spec scenario "Validation writes nothing").

## Migration Plan

Purely additive: new endpoints, one new screen, one new error attribute.
Deploy = normal build/ship; rollback = revert. No data or schema
migration; `version: 1` unchanged.

## Open Questions

None — preset set, endpoint shapes, and screen behavior are fixed by the
spec delta.