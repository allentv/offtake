# Design

## Context

See proposal.md for motivation. What shapes the approach:

- The gate is three commands — `uv run ruff check`, `uv run pytest -q`,
  `uv run pyrefly check` — documented in AGENTS.md, run by `mise run
  check`, and byte-matched by the CI `test` step. pytest + pyrefly came
  from the `add-static-typing-property-testing` change; ruff was added to
  this change at the user's request (superseding the original "lint
  tooling is a separate change" stance — the formatter is still deferred).
- Measured cost of the full gate on the current tree: ruff adds tens of
  ms, pytest ~0.5s, pyrefly ~1.5s → a ~2s hook stays well inside the
  repo's "seconds-fast" invariant.
- The repo is stdlib-first with a deliberately tiny dependency surface
  (runtime: PyYAML + boto3; dev: pytest, pyrefly, hypothesis,
  types-PyYAML, ruff). Ruff's formatter is deliberately not part of the
  gate (12 of 66 files would reformat — user decision recorded in
  D5/proposal); the linter (`ruff check`) is.
- No hook machinery exists: no `.pre-commit-config.yaml`, no non-sample
  `.git/hooks`, no `core.hooksPath` configured.
- `mise` is optional by design (previous change's risk register): the
  hook must work for contributors who only have uv.

## Goals / Non-Goals

**Goals:**

- A green local commit implies the gate was just run on that tree.
- Zero new runtime dependencies (ruff is dev-group only); enablement is
  one command; bypass is one git-native flag.
- Hook commands byte-identical to `mise run check` and CI, so parity is
  checkable mechanically.

**Non-Goals:**

- Security enforcement (CI stays authoritative; the hook is best-effort
  feedback).
- Code formatting (`ruff format --check`, black) — deferred to its own
  change; this change adopts the linter only.
- Other hook types (commit-msg, pre-push) — separate change if wanted.
- Replacing or weakening the CI pipeline (it gains the ruff command and
  nothing else).

## Decisions

### D1: Tracked `.githooks/` script + `core.hooksPath`, not a hook framework

A POSIX-sh `.githooks/pre-commit` tracked in the repo, enabled per clone
with `git config core.hooksPath .githooks`. Alternatives considered:

- **pre-commit framework** (python-pre-commit): the ecosystem default,
  but adds a dev dependency, a second config file, and per-hook
  clone/network machinery to enforce two commands a repo already runs —
  overhead that only pays off with many hooks across languages.
- **Copying into `.git/hooks`**: the default dir is untracked, so every
  clone silently drifts from the repo's documented behavior.
- Rejected both; the tracked script is reviewable in one file and needs
  only sh + git, which every contributor already has.

### D2: The hook runs the full gate, invoking commands directly

The hook runs `uv run ruff check`, `uv run pytest -q`, then
`uv run pyrefly check` — the same three commands, in the same order, as
the documented gate (spec parity scenario), NOT a subset and NOT via
`mise run check`. Order is fastest-first (ruff tens of ms, tests ~0.5s,
types ~1.5s) so the most common failures surface immediately:

- Skipping tests or types would let a hook-green commit carry a broken
  tree; the unit of "problems caught early" is the whole gate, and the
  full run costs ~2s.
- Calling the `uv run` commands directly keeps mise optional (a hook
  that requires mise would contradict the "mise is optional" decision
  from the previous change) and keeps every consumer's commands
  byte-comparable.

Future checks join as one more line in the same script, in gate order.

### D3: Enablement through `mise run setup`, manual one-liner documented

`mise run setup` becomes `uv sync --group dev && git config
core.hooksPath .githooks`; AGENTS.md documents the bare `git config` line
for non-mise contributors. Repo-local config only — it never touches
global git config. Trade-off: setup overwrites a contributor's existing
custom `core.hooksPath` for this repo; that override is documented, and
the fix (`git config --unset core.hooksPath`) is one line. Conditional
logic ("only set if unset") was rejected: hidden state beats a documented
unconditional step for a two-command repo.

### D4: Fail fast, fail loud, one escape hatch

`set -eu` short-circuits at the first failing command so the committer
sees the actual failing output rather than a summary; the script exits
with that command's exit code and, on failure, prints the bypass hint
(`git commit --no-verify`). No custom skip env var — `--no-verify` is
git-native, explicit at the point of use, and needs no second mechanism
to document or rot. If `uv` itself is missing, the hook says so and
blocks (the tree cannot be verified; `--no-verify` still works).

### D5: ruff as the linter — check only, configured narrow, zero-error

ruff joins the gate at the user's request. Decisions inside it:

- **Config**: `[tool.ruff] line-length = 120` (user-set; also the width
  a future `ruff format` adoption would enforce) and
  `target-version = "py311"` (the repo floor). Rule selection stays at
  ruff's defaults — no `select` overrides, no rule disables. Config may
  express style limits, never silences: disabling a rule to go green is
  a tracked config diff with review weight equal to code (same argument
  as design D3 of the static-type-checking change).
- **Zero-error path on the current tree** (4 findings): auto-fix the
  three fixable ones — UP017 `timezone.utc` → `UTC` (×2) and I001
  import-block ordering in `orchestrators/airflow.py` (the fix moves
  whole lines, so the pyrefly ignore comments travel with their imports;
  pyrefly must be re-run after, task 2.2) — and put a per-site
  `# noqa: BLE001` with its justification on the deliberate blind
  `except Exception` in `alerts.py` (commented there: never raise into
  the run's outcome path). One visible line, not a rule disable.
- **Formatter deferred**: `ruff format --check` would reformat 12 of 66
  files; the user chose linter-only for this change so the diff stays
  reviewable.

## Risks / Trade-offs

- [Hook makes commits feel slow] → measured ~2s total (ruff + tests
  ≈ 0.6s, pyrefly ≈ 1.5s); the hypothesis fast profile and pyrefly's
  ~1.5s bound growth; `--no-verify` exists for emergencies.
- [ruff's default rule set shifts across versions] → ruff pinned in
  uv.lock; a rule-set change surfaces as a gate failure to review, never
  a silent behavior change.
- [I001 auto-fix moves the airflow import block] → pyrefly ignore
  comments travel on their own lines; task 2.2 re-runs pyrefly after the
  fix.
- [Hook green ≠ CI green if commands drift] → commands are byte-identical
  across hook/mise/CI and the drift check is a mechanical grep in the
  task list; CI runs the gate regardless.
- [`setup` clobbering a custom `core.hooksPath`] → documented in
  AGENTS.md next to the command; repo-local scope only (D3).
- [Contributors skip the enablement step → no local checks] → spec'd
  explicitly as acceptable (best-effort); CI catches everything on push,
  and AGENTS.md lists the one-liner next to the other setup commands.
- [Hook blocks a commit whose failure is unrelated to the staged diff]
  → accepted: the gate is seconds-fast and runs on the whole tree by
  design (same scope as CI); scoping checks to changed files would break
  the parity invariant.

## Migration Plan

Additive except behavior-neutral lint fixes in `src/offtake/` (datetime
UTC alias, import ordering, one justified `# noqa`): one dev-group
dependency, one config block, one hook script, one CI command, docs.
Existing clones are unchanged until they run `mise run setup` (or the
documented `git config` line). Rollback: `git config --unset
core.hooksPath`, delete `.githooks/`, drop the ruff dependency + config
block + CI command, and revert the lint fixes. No contract changes to
roll back.

## Open Questions

- None blocking. Follow-up levers (separate changes if wanted):
  `ruff format --check` (formatter — 12-file reformat at line-length
  120), a pre-push or commit-msg hook.
