# Design

## Context

The hook (`.githooks/pre-commit`) currently runs the exact gate commands —
ruff, full pytest, pyrefly — with pytest and pyrefly concurrent (scheduling
from `parallelize-gate-checks` D2, preserved here). CI (`.woodpecker.yml`,
mirrored by `.github/workflows/ci.yml`) runs the same full gate on push. The
suite is ~1685 tests / ~24s; `uv run ruff check` is ~1s and pyrefly ~25s.
The `git-hooks` spec currently requires command *and* scope parity across
hook, `mise run check`, and CI; this change narrows parity to lint/type
scopes only (see proposal.md).

Measured mapping coverage drives the approach: of 77 non-dunder modules
under `src/offtake/`, only 36 have a same-stem test file; the rest belong to
groups (`webapi/*` → `test_webapi*`, `cli_*` → `test_cli*`, `audit_store` →
`test_audit*`, `orchestrators/airflow_*` → `test_airflow*`, …).

## Goals / Non-Goals

**Goals:**
- Hook pytest stage runs only tests related to the working-tree change when
  the mapping is confident.
- Fail safe: any uncertainty runs the full suite — CI stays authoritative
  (existing `git-hooks` requirement, unchanged).
- Deterministic, dependency-free, unit-testable selection logic.

**Non-Goals:**
- Scoping ruff or pyrefly (both stay full-repo; cheap and total).
- Scoping `mise run check` or the CI pipeline — both keep the full suite.
- Coverage- or import-graph-based selection (see D1 alternatives).
- Scoping the web (`pnpm test`) or chart CI gates.

## Decisions

**D1 — Deterministic name-group mapping, not coverage tracking.**
Selection is a pure function of changed paths: map each changed source file
to a *group key*, then select every existing `tests/test_*.py` whose name
contains that key. Key resolution, in order:
1. `src/offtake/<subpkg>/<file>.py` → try the subpkg name (`webapi`,
   `mcp`); if no test name contains it, fall back to (2).
2. Any other `.py` outside `tests/` → first underscore-separated segment of
   the filename stem (`audit_store.py` → `audit`, `cli_core.py` → `cli`,
   `airflow_api.py` → `airflow`, `offtake_jobs.py` → `offtake`).
3. Changed `tests/test_*.py` files are selected directly, by path.
Fail-safe full-suite triggers: a changed `.py` file whose key matches zero
test files; `tests/conftest.py` or any non-test file under `tests/`;
`pyproject.toml` (holds the pytest config); any `__init__.py`; any non-`.py`
file under `src/` (e.g. committed JSON schemas).
Changed files under `src/` that are not `.py` … covered above; all other
changed files (docs, charts, web, config, `dags/` non-Python) contribute no
tests — if nothing selects any test, the pytest stage is skipped with a
message and the commit proceeds on lint/types alone.
*Alternatives considered:* `pytest-testmon` — precise per-test coverage
selection, but adds a dev dependency, a `.testmondata` state file that must
be kept fresh, and coverage instrumentation on every run; rejected for a
first iteration, revisit if full-suite fallbacks fire frequently.
Import-graph introspection via pytest collection — precise but requires
importing the whole tree to compute reachability, costing about the suite
itself. Substring group keys over-match rather than under-match (extra
tests run = safe direction); under-matching only happens when a key matches
nothing, which is exactly the fallback trigger.

**D2 — Select on the working tree, not the index.** pytest executes the
working tree, which may carry unstaged and untracked edits beyond the
commit. The selection input is the union of staged, unstaged, and untracked
paths (`git diff --cached`, `git diff`, `git ls-files --others
--exclude-standard`), so the set matches what pytest will actually import.

**D3 — Mapping as a pure helper script; git plumbing stays in the hook.**
`.githooks/related-tests.sh` reads changed paths on stdin (one per line,
NUL-safe delimiter handled by the hook) and prints the selected test paths,
deciding full-suite as a literal `FULL` sentinel. The hook owns all `git`
calls and consumes the output. A pure stdin→stdout function is unit-testable
from pytest without git fixtures or a real repository
(`tests/test_related_tests.py`: feed path lists, assert selections —
including every fallback trigger). Pure POSIX sh, no new dependency.

**D4 — Scheduling and flags unchanged.** The pytest stage keeps
`-q -n 4 --dist loadfile`, stays in the foreground, and pyrefly stays the
background stage — the SIGINT-disposition constraint from
`parallelize-gate-checks` D2 applies regardless of how many test files run.
An empty selection skips only the pytest stage (message + success).

## Risks / Trade-offs

- [Mapping misses an indirectly-related test] → CI runs the full suite on
  every push (existing authoritative-gate requirement); group keys
  over-match by construction; uncertain mappings run the full suite
  locally.
- [Group-key renames silently degrade selection] (e.g. a test file renamed
  so a key no longer matches) → the zero-match fallback turns that into a
  full-suite run, not a skipped one; `tests/test_related_tests.py` pins the
  rule against the live inventory.
- [Hook output becomes less obviously "the gate"] → the hook prints which
  selection mode ran (related paths, full suite, or skipped), and AGENTS.md
  documents the scoped-hook vs full-CI split.
- [Unstaged edits outside the commit widen selection] → accepted in D2:
  over-selection is safe; under-selection is the failure mode to avoid.

## Migration Plan

None: the hook is already enabled per clone; the change ships as an ordinary
commit. Rollback is a revert.

## Open Questions

None — the spec delta and task breakdown settle the observable behavior.
