# Design

## Context

`parse_job_spec` (`src/offtake/jobspec.py`, 260 lines) validates by raising
`JobSpecError` at the first failing rule — roughly fifteen `raise` sites,
each carrying a human-readable `message` and a `field` path, plus
`line`/`column` for YAML syntax failures (attached by
`parse_job_spec_text`). Callers:

| Entry point | Path | Reports today |
| --- | --- | --- |
| Deploy | `AirflowAdapter.validate` → `deploy` (`airflow_api.py:210-246`) | **accumulates** `problems[]`, raised as `JobSpecError("\n".join(problems))` |
| CLI (`load_job_spec`) | `cli.py:151` prints `offtake: {e}` → exit 2 | first violation |
| `POST /api/jobs/validate` | `jobs_routes._error_payload` → 400 envelope | first violation (`message` + `field`) |
| `offtake import` pre-validation | `cli_import.py:137` | first violation |
| `offtake doctor` | `doctor.py:204` | first violation |

Deploy already wraps per-job `parse_job_spec` calls in a loop and joins the
results, so multi-problem messages are an established pattern in this
codebase — only the single-parser surfaces are fail-fast. See
proposal.md for why the spec must stop describing both.

## Goals / Non-Goals

**Goals:**

- One validation pass that reports every rule violation, in a deterministic
  order, on every surface that calls `parse_job_spec`.
- Keep `JobSpecError`'s existing single-problem fields meaningful so no
  caller has to branch on "zero or many".
- Leave exit codes, validation strictness, and single-problem message text
  byte-identical.

**Non-Goals:**

- Line/column for *semantic* errors — still only for YAML syntax failures,
  where the parser supplies marks (unchanged from `add-job-scaffold` D2).
- Accumulating YAML syntax errors — `yaml.safe_load` stops at the first
  parse error by nature.
- Changing `spec version: 1`, the schema, or any validation rule's
  strictness. This adds reporting, not new rejections.
- Reordering or rewording existing messages.

## Decisions

### D1 — Accumulate inside `parse_job_spec`, once

The collection happens in the single parser, so CLI, endpoint, import,
doctor, and deploy all inherit it without each re-implementing rule order.
**Alternatives:** *accumulate per caller* (each loops jobs and re-states the
rules) — rejected: five copies of the rule order will drift, which is how
this contradiction arose; *accumulate only at the validate endpoint* —
rejected by explicit user choice in proposal; it would leave the spec
describing two reporting modes and keep the CLI N-round-trip fix cycle.

### D2 — `JobSpecError` carries an ordered `problems` list; `message`/`field` stay the first

`JobSpecError` gains `problems: list[Problem]` where `Problem` is
`(message, field)`. `str(exc)` becomes the newline-joined messages — the
same shape `deploy` already raises — and `field` remains the first
problem's field, `line`/`column` unchanged for syntax errors.

Why this shape: `cli.py:151` and `doctor.py:204` print `str(exc)` and get
every problem with **zero changes**; the 400 envelope reads `.problems[0]`
for `message`/`field` (preserving the ratified keys) and `.problems` for
the new list; `app.py:_job_spec_error` only logs the string. Nothing
regexes the message — verified across all five call sites.

**Alternative rejected:** replacing `message`/`field` with the list only —
that breaks the envelope ratified two commits ago and forces every caller
to handle an empty-list case for no gain. The house pattern is additive
(`JobSpecErrorBody` already documents itself as "D1's additive error
context").

### D3 — Ordering is document order, never lexicographic

Problems appear in the order the spec is written: jobs in array order, and
within a job the order the rules are checked (which follows the schema's
field order). Sorting by field path string would put `jobs[10]` before
`jobs[2]`; sorting by message would be meaningless. Document order is what
an author sees when they open the file.

### D4 — Collect at rule granularity, stop only at fatal structure

- **Fatal, raise immediately:** spec is not a mapping; unsupported
  `version`; `jobs` absent or not a list. Nothing per-job can be evaluated,
  so a lone error is the honest answer (spec scenario pins this).
- **Per job:** record the failure and continue to the next job — a
  non-mapping entry becomes `jobs[i]: must be a mapping`, not a stop.
- **Within a job:** evaluate independent rules and collect each failure;
  skip only the checks whose precondition just failed (if `target` is not a
  string, the `prod`/`apply` cross-check cannot run). Unknown keys and a
  bad cron in the same job are both reported.
- **Duplicate detection still scans every job:** populate `seen` even for
  jobs that produced other errors, otherwise a duplicate name could be
  swallowed by an earlier failure on the same job.

### D5 — NewJob.tsx renders the list, not a single chip

The screen's existing debounced validation and field-chip rendering stay;
the 400 handler maps `error.problems[]` to one row per problem (message +
field path), keeping the first entry in the position the current single
error occupies. The panel is a list, so a five-error file is one screen.

**Alternative:** grouping by field — rejected: problems rarely share a
field, so grouping buys nothing and adds layout code.

## Risks / Trade-offs

- [Existing tests assert first-violation-only] → `tests/test_jobspec.py`
  is rewritten to assert the full ordered set; single-problem message
  assertions stay byte-identical and pass unchanged.
- [A pathological spec produces hundreds of problems] → the validate
  endpoint's input is already capped (64 KiB body), and each job yields a
  bounded number of problems, so output is bounded by input; no cap or
  truncation logic added.
- [Partial evaluation could report a nonsense pair (e.g. `apply: true`
  requires `prod` when `apply` isn't a boolean)] → each cross-check gates
  on its inputs' validity first (D4), so a problem is only reported when
  its premise held.
- [Ordering looks arbitrary to users] → document order (D3) is
  deterministic and matches the file they are editing.
- [Deploy path double-counts now that the parser accumulates] → deploy
  keeps its own loop for the version/project/job-shape problems it checks
  itself; its per-job `parse_job_spec` call already receives a single-job
  spec, so it collects that job's problems and appends them — no
  duplication, same output shape.

## Migration Plan

Pure behavior change behind an additive envelope: deploy normally (static
`web` build for the screen, image rebuild for `src/`). Single revert
re-enters fail-fast; no data, no schema, no config.

## Open Questions

None — the reporting direction was chosen by the user (accumulate) and is
carried through the spec delta.
