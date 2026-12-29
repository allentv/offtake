# Tasks

## 1. Hook script

- [x] 1.1 Create tracked `.githooks/pre-commit` (POSIX sh, `set -eu`,
  executable bit; fails fast with a clear message if `uv` is missing; runs
  `uv run ruff check`, `uv run pytest -q`, `uv run pyrefly check` in that
  order — the documented gate, fastest first; on failure prints the failing
  step and the `git commit --no-verify` bypass hint; design D2/D4). Verify:
  `sh -n .githooks/pre-commit` exits 0 and `./.githooks/pre-commit` exits 0
  on the clean tree.

## 2. Ruff adoption

- [x] 2.1 ruff as a dev-group-only dependency plus `[tool.ruff]` config in
  `pyproject.toml` (`line-length = 120`, `target-version = "py311"`, default
  rule set — no `select` overrides, no rule disables; design D5). Verify:
  `uv sync --group dev` succeeds, `[project] dependencies` unchanged (still
  PyYAML + boto3), and `grep -A2 "tool.ruff" pyproject.toml` shows the config.
- [x] 2.2 Zero-error tree: run `uv run ruff check --fix` (UP017 ×2,
  I001 import block in `src/offtake/orchestrators/airflow.py`) and add the
  per-site `# noqa: BLE001` with justification on the deliberate blind
  `except Exception` in `src/offtake/alerts.py`. Verify: `uv run ruff check`
  exits 0 AND `uv run pyrefly check` still exits 0 (the I001 fix moves the
  airflow import lines carrying pyrefly ignore comments).

## 3. Gate wiring & docs

- [x] 3.1 Wire the three commands byte-identically: `.githooks/pre-commit`,
  `mise.toml` (`check` = `uv run ruff check && uv run pytest -q && uv run
  pyrefly check`; `setup` gains `git config core.hooksPath .githooks`), and
  `.woodpecker.yml` (test step gains `uv run ruff check` as its first check
  command). Verify: a grep comparison shows the same three commands in the
  same order in all three places; after `mise run setup`,
  `git config core.hooksPath` prints `.githooks`.
- [x] 3.2 Update AGENTS.md (commands block gains `uv run ruff check` and the
  enablement line + non-mise `git config core.hooksPath .githooks` one-liner;
  gate paragraph documents the three commands, the hook, `--no-verify` as the
  only bypass, and ruff's per-site `# noqa` policy; layout gains
  `.githooks/` and the CI line mentions ruff) and add `.githooks/` to
  README's layout list. Verify: `grep -n "core.hooksPath" AGENTS.md` finds
  the documented line; the three commands appear in AGENTS.md in gate order;
  no stale two-command gate claim remains.

## 4. Behavior verification (spec scenarios)

- [x] 4.1 Blocked-commit scenario: with the hook enabled, introduce a
  deliberate lint violation, stage a scratch file, attempt a real
  `git commit`; observe the hook's ruff failure output and non-zero exit,
  confirm `git log -1 --format=%H` is unchanged (no commit created), then
  revert the violation and remove/unstage the scratch file. Record exact
  commands + output.
- [x] 4.2 Bypass scenario: demonstrate `--no-verify` skips the hook while a
  plain attempt runs it (use a commit-free method if git supports one — e.g.
  comparing `git commit --dry-run` output with and without `--no-verify`;
  otherwise make one scratch-only commit and undo it with
  `git reset --mixed HEAD~1`, leaving HEAD and the index as found). Confirm
  HEAD unchanged at the end. Record exact commands + output.
- [x] 4.3 Fresh-clone enablement scenario: `git config --unset
  core.hooksPath`, run the documented manual one-liner
  `git config core.hooksPath .githooks`, confirm
  `git config core.hooksPath` prints `.githooks` and the hook fires (repeat
  the 4.1 block attempt or invoke the hook via git), then leave the config
  enabled. Record output.

## 5. Integration gate

- [x] 5.1 All green on the restored tree: `sh -n .githooks/pre-commit`,
  `./.githooks/pre-commit`, `uv run ruff check`, `uv run pytest -q`,
  `uv run pyrefly check`, `docker compose config -q`, and
  `openspec validate add-pre-commit-hook --strict` each exit 0; the parity
  grep from 3.1 still passes; `git status` shows no stray scratch files or
  unintended changes beyond this change's own files.

## Workflow follow-up

- Archive after review: `openspec archive add-pre-commit-hook` (no capability
  overlaps with the other pending changes; archive order relative to them is
  free).
