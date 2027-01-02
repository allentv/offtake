# Verification — what runs where

Every quality claim this project makes has a machine-generated source. This
page is the index: each evidence source, where it runs, and the exact command
that reproduces it on your machine.

## Evidence sources

| Evidence | Where it runs | Trigger | Reproduce locally |
|---|---|---|---|
| Lint + tests + type check (the gate) | pre-commit hook (`.githooks/pre-commit` — pytest scoped to related tests) and Woodpecker (`test` — full suite) | every commit, every push | `mise run check` |
| Compose stack validity | Woodpecker (`compose-config`) | every push/PR | `docker compose config -q` |
| Public CI check | GitHub Actions ([`ci.yml`](https://github.com/allentv/offtake/blob/main/.github/workflows/ci.yml)) | every push and pull request | `mise run check && docker compose config -q` |
| Test coverage percentage | GitHub Actions (`ci.yml` — job summary + `coverage.json` artifact) | every push/PR | `uv run pytest -q --cov=offtake --cov-report=term` |
| Docs build (dead links fail) | GitHub Actions (`docs.yml`) | every push/PR | `mise run docs-build` |
| OpenSSF Scorecard | GitHub Actions (`scorecard.yml`) → repository Security tab | push to `main`, weekly | `scorecard --repo=github.com/allentv/offtake` |
| CodeQL (Python, JS/TS) | GitHub Actions (`codeql.yml`) → Security tab | push/PR, weekly | `gh workflow run codeql.yml` (re-runs the identical analysis) |
| §8 acceptance report | `pipelines/acceptance.sh` against a running stack (manual) | manual | `pipelines/acceptance.sh --confirm-destructive` |

## What each source proves

- **The gate** (`mise run check` = `uv run ruff check` → `uv run pytest -q` →
  `uv run pyrefly check`) runs over the full suite in your shell and in
  CI. The pre-commit hook runs the same commands, with lint and type
  check at full scope but its pytest stage limited to tests related to
  your staged, unstaged, and untracked changes
  (`.githooks/related-tests.sh`, with a fail-safe fallback to the full
  suite). The
  [Woodpecker pipeline](https://github.com/allentv/offtake/blob/main/.woodpecker.yml)
  is the primary gate (it re-runs the full suite on every push and stays
  authoritative); the GitHub Actions
  `ci.yml` mirrors it so the result is publicly visible in the repository's
  checks UI. Both files carry a cross-reference comment — change a command
  in one, change it in the other.
- **Coverage** is measured only in the public workflow and is *report-only*:
  it appears in the run summary and as a downloadable `coverage.json`
  artifact, and it never changes the gate's pass/fail result (no threshold).
- **Security scanning**: the [Scorecard workflow](https://github.com/allentv/offtake/blob/main/.github/workflows/scorecard.yml)
  publishes a maintained-signal score to the Security tab and feeds the
  badge in the README; [CodeQL](https://github.com/allentv/offtake/blob/main/.github/workflows/codeql.yml)
  analyzes `src/offtake` (Python) and `web/` + `docs/www/`
  (JavaScript/TypeScript). Both pin every third-party action to a full
  commit SHA. Vulnerability reports go through
  [GitHub private vulnerability reporting](https://github.com/allentv/offtake/security)
  — see `SECURITY.md` in the repository root for the supported version line.
- **The acceptance report** walks the six [MVP-SCOPE](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md)
  §8 demo steps against a live `docker compose` stack and writes
  `acceptance-report.md` (gitignored — regenerate, don't commit it): a
  PASS/FAIL/SKIP row per step with the git SHA, a UTC timestamp, and
  evidence excerpts. Steps that delete or mutate persisted state only run
  with `--confirm-destructive`; without the flag they record SKIP. Exit
  codes: `0` all steps pass or skip, `1` at least one step failed, `2` a
  precondition failed (unreachable stack, dirty tree — no report written).

## Badge meanings (README)

| Badge | Points at |
|---|---|
| CI | the `ci.yml` run for the newest commit on `main` |
| docs | the `docs.yml` build (the dead-link gate) |
| License | Apache-2.0 (`LICENSE`) |
| OpenSSF Scorecard | the published score for this repository |

::: tip Keep the two CI definitions honest
`.woodpecker.yml` and `.github/workflows/ci.yml` must list the same gate
commands. There is deliberately no test asserting their source text — the
cross-reference comments in both files are the drift check; review both when
either changes.
:::
