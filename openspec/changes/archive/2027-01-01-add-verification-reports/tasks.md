# Tasks

## 1. Public CI gate with coverage

- [x] 1.1 Create `.github/workflows/ci.yml` running `uv sync --group dev`,
      `uv run ruff check`, `uv run pytest -q`, `uv run pyrefly check`, and
      `docker compose config -q` on push and pull request, with a
      cross-reference comment pointing at the `.woodpecker.yml` `test` /
      `compose-config` steps (and vice versa); verify by observing the
      workflow run green on the current tree from the repository's checks
      UI.
- [x] 1.2 Add `pytest-cov` to the dev dependency group in
      `pyproject.toml` (runtime dependency list untouched) and verify
      `uv sync --group dev && uv run pytest -q --cov=offtake
      --cov-report=term` prints a coverage percentage while the plain gate
      command's exit behavior stays unchanged.
- [x] 1.3 Wire coverage into `ci.yml` (`--cov=offtake
      --cov-report=json`, percentage written to the job summary,
      `coverage.json` uploaded as an artifact); verify from a workflow run
      that the summary states the percentage and the artifact downloads.

## 2. Security scanning and policy

- [x] 2.1 Create `SECURITY.md` naming the supported version line and
      GitHub private vulnerability reporting as the channel; verify the
      file states both (no invented email address).
- [x] 2.2 Add the official OpenSSF Scorecard workflow (actions pinned to
      full commit SHAs, `security-events: write`, default branch +
      schedule); verify a run completes and the Scorecard badge URL
      resolves for this repository.
- [x] 2.3 Add the official CodeQL workflow for `python` and `javascript`;
      verify a run completes and findings appear in the repository's
      security tab (empty result set acceptable).
- [x] 2.4 Enable GitHub private vulnerability reporting for the repository
      (Security-tab setting, manual); verify the Security tab offers
      "Report a vulnerability".

## 3. Acceptance script and run

- [x] 3.1 Create `pipelines/acceptance.sh` walking the MVP-SCOPE §8 steps with per-step PASS/FAIL/SKIP capture, `--confirm-destructive`
      gating for the artifact-volume step, and `acceptance-report.md`
      emission (git SHA, UTC timestamp, no credentials); verify `bash -n`
      passes and that running it against an unreachable stack fails
      preconditions with a non-zero exit instead of a partial report.
- [x] 3.2 Add `acceptance-report.md` to `.gitignore`; verify
      `git status --porcelain` stays empty after a script run.
- [x] 3.3 Execute the full acceptance against a clean `docker compose up`
      stack; verify `acceptance-report.md` records every §8 step (steps
      1–6 all PASS, destructive step confirming via flag) and the script
      exits 0.

## 4. Documentation, badges, integration

- [x] 4.1 Create `docs/verification.md` — what runs where (hook,
      Woodpecker, GitHub Actions, Scorecard, CodeQL, acceptance) with the
      local reproduction command per report — and register it in the
      VitePress nav; verify `mise run docs-build` passes with no dead
      links.
- [x] 4.2 Add the README badge row (public CI status, docs build,
      license, OpenSSF Scorecard); verify each badge URL resolves and
      points at this repository.
- [x] 4.3 Run the full gate `mise run check` and verify 0 errors across
      ruff, pytest, and pyrefly.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied
  (`openspec archive add-verification-reports --yes`).
- Verify the archived result (`openspec validate --specs`).
