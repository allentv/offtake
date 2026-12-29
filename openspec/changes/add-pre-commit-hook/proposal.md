# Proposal

## Why

The quality gate (`uv run ruff check`, `uv run pytest -q`,
`uv run pyrefly check`) only runs when someone remembers to run it or CI
does — problems are caught after commit, not early. A tracked pre-commit hook that invokes the same gate
makes every local commit an early gate run, without adding tooling
dependencies to a deliberately minimal, stdlib-first repo.

## What Changes

- **Tracked hook script**: `.githooks/pre-commit` (POSIX sh, no
  dependencies) runs the documented local gate — `uv run ruff check`,
  `uv run pytest -q`, `uv run pyrefly check` (fastest first) — and blocks
  the commit with a clear message when any of them fails. Structure keeps
  "add a future check" to one extra line.
- **Linting with ruff**: `uv run ruff check` (dev-group only;
  `line-length = 120`, `target-version = "py311"`, otherwise ruff's
  default rule set) joins the gate everywhere — hook, `mise run check`,
  CI, and AGENTS.md run the same three commands in the same order. The
  tree is brought to zero violations: automatic fixes plus one justified
  per-site `# noqa`. Suppressions are per-site only, mirroring the
  pyrefly policy (this supersedes the original "lint tooling is out of
  scope" stance; the formatter stays out — see Impact).
- **One-command enablement per clone**: `git config core.hooksPath
  .githooks` wires the tracked script; `mise run setup` performs it
  automatically, and AGENTS.md documents the manual one-liner for
  contributors not using mise.
- **Bypass stays git-native**: `git commit --no-verify` is the only
  documented escape hatch (explicit at the point of use). The hook is
  early feedback, never a security boundary — CI remains the authoritative
  gate: its `test` step gains `uv run ruff check` beside the other two
  gate commands.
- **Docs**: AGENTS.md gains the enablement line and states that the hook
  runs the same gate commands as `mise run check` and CI.

## Capabilities

### New Capabilities

- `git-hooks` — local commit hygiene: the pre-commit hook runs the shared
  gate before a commit lands, installation is one tracked-file +
  config-line step, bypass is explicit, and CI stays authoritative.
- `linting` — the ruff gate: zero-error `ruff check` over first-party
  Python, per-site suppression policy, and membership in the
  byte-identical local/CI/hook command set.

### Modified Capabilities

- none (`dev-environment` keeps owning the gate command itself; this
  change only adds another consumer of it, so no overlap with the pending
  `add-static-typing-property-testing` change).

## Impact

- Affected code: new `.githooks/pre-commit`; `pyproject.toml` + `uv.lock`
  (ruff, dev-group only); `mise.toml` (`check` gains ruff, `setup` also
  sets `core.hooksPath`); `.woodpecker.yml` (test step gains
  `uv run ruff check`); `AGENTS.md` + `README.md`; behavior-neutral lint
  fixes in `src/offtake/` (UTC alias, import order, one `# noqa`).
- No new runtime dependencies (ruff is dev-group); no pre-commit
  framework, no node; contracts untouched (CLI exit codes, job spec v1,
  D7 layout).
- Out of scope: commit-msg/other hook types, code formatting
  (`ruff format --check` / black — 12 of 66 files would reformat;
  separate change if wanted), replacing or weakening the CI gate, forced
  hook installation for contributors who manage their own hooks
  (documented opt-in).
