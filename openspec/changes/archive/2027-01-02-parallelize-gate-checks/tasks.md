# Tasks

## 1. Dependency setup

- [x] 1.1 Add `pytest-xdist` to `[dependency-groups].dev` in
  `pyproject.toml` and regenerate `uv.lock`. Verify: `uv sync --group
  dev && uv run python -c "import xdist"` exits 0, the new pin appears
  under the dev group only, and `uv lock --check` passes (runtime
  dependency set untouched).
- [x] 1.2 Confirm the runtime install gains nothing: verify from the
  lock that `pytest-xdist` (and its `execnet` transitively) are
  dev-group-only entries. Verify: `uv export --no-dev --quiet` output
  contains neither package.

## 2. Load validation (adoption precondition)

- [x] 2.1 Run the suite 3× with `uv run pytest -q -n 4 --dist loadfile`
  while the machine is under synthetic load (e.g. `stress`-style
  background CPU load or a parallel `make -j`), and 1× without load.
  Verify: all 4 runs exit 0 with the same 1685-test result set.
- [x] 2.2 If a wall-clock/subprocess-budget assert fails under load,
  widen that specific budget with an inline comment naming CPU
  contention as the reason — never delete or xfail the assert, and never
  touch ruff/pyrefly config. Verify: the previously failing run passes
  3× under the same load, with `uv run ruff check` still clean.

## 3. Gate surfaces and docs (parity: all move together)

- [x] 3.1 Restructure `.githooks/pre-commit`: ruff first unchanged;
  then run `uv run pytest -q -n 4 --dist loadfile` and `uv run pyrefly
  check` concurrently, aggregating both exit codes so any failure blocks
  the commit with its own output. Verify: three injections on a scratch
  commit — a lint violation blocks fast with ruff output, a type error
  blocks with pyrefly output even while pytest runs, a failing test
  blocks with pytest output; a clean tree commits.
- [x] 3.2 Update the pytest stage on the other three surfaces to `uv run
  pytest -q -n 4 --dist loadfile` (GitHub Actions keeps its `--cov`
  flags after the distribution flags). `mise run check` keeps sequential
  stages — concurrency is hook-only after validation showed every mise
  context failing 6/6 under it (finding recorded in design D2); CI steps
  stay sequential. Verify: `mise run check` exits 0 on a clean tree and
  non-zero on an injected type error; grepping the four surfaces shows
  identical command strings and scopes.
- [x] 3.3 Update AGENTS.md: the commands block's `uv run pytest` line
  and the gate paragraph's description of stage ordering/parallelism.
  Verify: read-back shows every documented gate command matches the
  four surfaces exactly.

## 4. Integration checks

- [x] 4.1 Run the full gate end to end on a clean tree (`mise run
  check`) and confirm wall time is recorded (before ~60s vs after).
  Verify: all three stages green and the total is ≤ ~35s on this
  machine, or the shortfall is documented in the change.
- [x] 4.2 Verify parity and determinism together: the distributed suite
  gives the same outcome as a serial run (`uv run pytest -q -p
  no:xdist` comparison on the same tree) and the two-process HA test
  file passes distributed. Verify: both runs report 1685 passed with
  identical pass/fail sets.
- [x] 4.3 Validate the change artifacts: `openspec validate
  parallelize-gate-checks --strict` exits 0.

## Workflow follow-up

- Archive with `openspec archive parallelize-gate-checks --yes` after
  implementation review, then `openspec validate --specs`, then commit
  in logical groups (dependency+surfaces together to keep parity
  unbroken at every commit).
