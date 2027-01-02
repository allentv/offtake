# Design

## Context

The gate runs three checks sequentially on every local commit and in CI:
ruff (~1s), pytest (1685 tests, ~56s, single-process), pyrefly (~3s).
The suite is structurally parallel-safe — a scout audit found every test
writes under `tmp_path`, env/cwd changes go through `monkeypatch`, ports
are ephemeral (`port=0` / `_free_loopback_port`), shared sinks reset in
autouse fixtures, and hypothesis deadlines are `None` throughout. See
proposal.md for the motivation and expected savings (~60s → ~25–30s).

Constraints this design must hold: byte-identical gate parity across all
surfaces, the closed runtime-dependency list (dev-group additions are
allowed but flagged), deterministic tests, and no severity/scope changes
anywhere in ruff or pyrefly config.

## Goals / Non-Goals

**Goals:** halve green-commit gate wall time; keep the command set and
scopes identical across the four gate surfaces; keep results identical
to a serial run.

**Non-Goals:** changing what the checks check (no rule/scope/severity
edits); making CI structurally parallel (Woodpecker step DAG); caching
lever adoption (`pytest --lf`, `--no-verify` workflows — already
documented, unchanged); eliminating the remaining serial fraction
(collection + interpreter startup, ~5–10s).

## Decisions

**D1: `pytest-xdist` with `-n 4 --dist loadfile`, not `-n auto`.**
`auto` sizes to cores; on a loaded machine (the observed failure mode —
a 60s subprocess-budget test flaked under load this session) oversubscription
turns wall-clock asserts into flakes. 4 workers capture most of the
parallel win (56s → ~20–30s) with headroom for the machine's other
work. `--dist loadfile` is the cheapest ordering guarantee: one test
module per worker, so any residual intra-module ordering assumption
holds without analysis. Alternatives: `--dist loadscope` (needs
namespace awareness, no benefit here), `--dist load` (finer spread,
breaks per-module locality for no measured gain). Worker count is a
one-line knob if load-validation shows 4 is conservative or aggressive.

**D2: pyrefly runs concurrently with pytest in the hook only; ruff stays
strictly first; mise and CI stay sequential.**
Ruff fails in ~1s — running it alone first gives the fastest common
failure (lint) without paying for a test run. Pytest and pyrefly are
independent read-only checks over the same tree; overlapping them saves
pyrefly's ~3s on green runs and surfaces type errors no later than test
completion. In the hook (POSIX sh) this is `pyrefly & … wait $pid`,
collecting both exit codes. Alternative: pure reorder (pytest before
pyrefly) — strictly worse, it serializes when concurrency is free.

*Validated constraint (from apply session — root cause proven): the
failures are POSIX signal inheritance. Shells hand async (`&`)
commands SIGINT/SIGQUIT set to SIG_IGN; that ignore survives every
subsequent `exec`, CPython respects it at startup (no KeyboardInterrupt
handler is installed), and the `dev up` children the tests spawn can
therefore never process the SIGINT the tests send — they sit in
`serve_forever` until the test's 20s budget expires and its cleanup
`kill()`s them (the `returncode: -9` in every failure). Chain probes
confirmed: `mise exec` + async and git-hook + async both yield
`getsignal(SIGINT) == SIG_IGN`, while every foreground spawn (tool,
mise, and git-hook contexts alike) installs the handler, matching 10+
green foreground runs against 7/7 failures for async pytest.
Consequently: pytest must be the FOREGROUND stage everywhere; the hook
backgrounds pyrefly only (pyrefly's signal disposition is irrelevant)
and still overlaps the two stages; `mise run check` runs the three
commands sequentially (~24s, within 4.1's ≤35s target); CI steps run
them sequentially. The linting delta's MAY-per-scheduling and D3's
per-surface scheduling freedom cover all of this.*

**D3: parity is equality across surfaces, scheduling may differ.**
The four surfaces have different schedulers (sh hook, mise task,
Woodpecker steps, GitHub Actions steps). CI runners already parallelize
processes, so they may keep sequential steps as long as the command
strings match. The specs are updated to pin the *command set and
scopes* as the parity contract, explicitly decoupling it from stage
ordering — this is a spec-level rewording, recorded in the deltas.

**D4: gate-timing budget stays what the suite actually meets.**
The `Gate timing` scenario's "a few seconds" is aspirational today
(56s serial); distribution moves it toward the claim but the scenario
is not re-baselined here — the delta only updates the command and adds
outcome-equivalence, leaving the aspirational wording to a future
measurement-driven change.

## Risks / Trade-offs

- [Contention flakes in wall-clock asserts (`test_develop_bounds`,
  `test_develop_lease` `elapsed < 2.0`; subprocess budgets)] → load
  validation runs the suite 3× under synthetic load with `-n 4` before
  adoption; any failure hardens the budget (not the assert) with a
  comment, as a task in this change.
- [xdist hides test-order dependencies] → `--dist loadfile` keeps
  per-module locality; the suite currently has no cross-module ordering
  contract (scout audit), and serial CI parity remains available via
  `-p no:xdist` for bisection if ever needed.
- [CI `--cov` interaction] → pytest-cov is xdist-aware (combines worker
  coverage); the GH Actions step keeps its `--cov` flags after the
  distribution flags. Verified in the validation task.
- [Development-group dependency creep] → `pytest-xdist` is dev-only,
  same category as hypothesis/ruff; runtime install set proven unchanged
  by the existing dev-group-only scenarios.

## Migration Plan

Land as one change: dependency + all four surfaces + docs move together
in the same commit series (parity must never be observed broken). If
validation fails, the change is abandoned before touching surfaces — no
rollback needed after adoption, since reverting is the same atomic edit
in reverse.

## Open Questions

None — worker count (D1) and concurrency shape (D2) are decided above;
both are one-line knobs if load validation disagrees with the estimate.
