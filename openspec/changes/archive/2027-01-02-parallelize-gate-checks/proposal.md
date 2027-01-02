# Proposal

## Why

The pre-commit gate is the tightest feedback loop in the project, yet it
takes ~60s per commit because `pytest` (1685 tests, ~56s of that ~60s)
runs single-process on a multi-core machine while `pyrefly` (~3s) waits
in line behind it. A multi-commit session pays the full serial cost once
per commit; halving it roughly doubles local iteration speed.

## What Changes

- Add `pytest-xdist` to the dev dependency group (flagged addition to the
  uv-managed dev set; runtime dependency set unchanged) and run the test
  stage as `uv run pytest -q -n 4 --dist loadfile` — 4 workers, capped
  rather than `auto` because the suite includes subprocess-budget tests
  that already flaked once under machine load, and `loadfile` as the
  cheapest ordering guarantee (one test module per worker).
- Reorder the gate's scheduling **in the pre-commit hook**: `ruff` still
  runs first (fail-fast lint, ~1s), then `pytest` and `pyrefly` run
  concurrently instead of sequentially. `mise run check` and CI keep
  sequential scheduling (every mise context failed 6/6 under concurrency
  during validation — recorded in design D2). The three command strings
  and their scopes are unchanged on every surface; only the hook's
  scheduling changes.
- Update all gate surfaces together so byte-identical parity holds:
  `.githooks/pre-commit`, `mise.toml`, `.woodpecker.yml`, and
  `.github/workflows/ci.yml`, plus the AGENTS.md command documentation.
- Precondition before adoption: validate the suite 3× under synthetic
  load with `-n 4` and confirm no flakes in the timing-sensitive set
  (subprocess-budget and wall-clock asserts); harden those budgets if
  validation surfaces a real contention failure.

Expected result: gate wall time ~60s → ~25–30s on a green commit.

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `git-hooks` — the gate requirement enumerates the exact commands and
  their order ("fastest first") and requires hook/`mise run check`/CI
  command parity; the pytest stage gains distribution flags and the
  pytest/pyrefly stages become concurrent.
- `linting` — the shared-gate requirement pins "the same three commands
  in the same order everywhere (ruff first)"; its parity scenario names
  `uv run pytest -q` and the sequential order verbatim.
- `property-testing` — its gate-timing scenario runs `uv run pytest -q`
  on the full suite; the gate invocation of that suite gains `-n 4
  --dist loadfile`.

## Impact

- **Dependencies**: `pyproject.toml` `[dependency-groups].dev` +
  `uv.lock` gain `pytest-xdist` (dev-group only; `hypothesis`-style
  constraint — production installs unaffected, covered by existing
  dev-environment requirements).
- **Gate surfaces (4 command lists change together)**:
  `.githooks/pre-commit`, `mise.toml` `[tasks.check]`,
  `.woodpecker.yml` test step, `.github/workflows/ci.yml` pytest step
  (keeps its `--cov` flags after the distribution flags).
- **Docs**: AGENTS.md commands block + gate paragraph.
- **Tests**: the suite itself is unchanged; determinism risk is CPU
  contention on timing asserts (see precondition above).
- **CI**: the CI `test` step runs the same distributed command — CI
  machines get the same speedup; Woodpecker step structure unchanged.
- **Non-goals**: no severity/rule/scope changes anywhere; `--lf`/`--no-verify`
  remain documented workflows, not gate behavior; hook bypass policy
  unchanged.
