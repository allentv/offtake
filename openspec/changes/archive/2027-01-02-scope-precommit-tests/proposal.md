# Proposal

## Why

The pre-commit hook runs the full 1685-test suite (~24s) plus lint and types
on every commit, while CI re-runs the identical full gate on push — duplicated
work that grows with the suite. Contributors committing a one-line change to a
single module pay for the whole suite twice per change (hook now, CI on push).

## What Changes

- The pre-commit hook keeps `uv run ruff check` and `uv run pyrefly check` at
  full scope, but scopes `uv run pytest` to the tests related to the staged
  changes, selected by a deterministic file-to-test mapping (design D1) with a
  fail-safe fallback to the full suite when the mapping is uncertain.
- `mise run check` and the CI `test` step keep running the full suite — CI
  stays the authoritative gate on every push (unchanged requirement in
  `git-hooks`).
- **BREAKING (spec)**: the `git-hooks` command-parity requirement ("the same
  commands, over the same scopes, as `mise run check` and the CI `test`
  step") is narrowed: parity holds for the commands themselves and for
  lint/type scopes; pytest scope may differ between the hook and the
  full-suite surfaces.
- AGENTS.md's gate description is updated in the same change to document the
  scoped hook vs. full `mise run check`/CI split.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `git-hooks`: the "Commits run the shared quality gate" requirement changes —
  the hook's pytest stage runs only tests related to the staged changes (by
  the mapping and fallbacks in design D1), lint and type stages stay at full
  scope, and the "same scopes" parity scenario is replaced by a scoped-hook /
  full-CI pair of scenarios. The enablement and bypass requirements are
  unchanged.

## Impact

- `.githooks/pre-commit` — pytest stage becomes selection + run.
- `openspec/specs/git-hooks/spec.md` — synced delta (via archive).
- `AGENTS.md` — gate description paragraph.
- No source, test, or CI pipeline changes: `.woodpecker.yml` and
  `.github/workflows/ci.yml` keep the full suite.
- Risk: the mapping can miss an indirectly-related test locally; accepted
  explicitly — CI runs the full suite on every push (existing
  "CI stays authoritative" requirement covers the gap), and the mapping fails
  safe to the full suite whenever a changed file maps to no test group.
