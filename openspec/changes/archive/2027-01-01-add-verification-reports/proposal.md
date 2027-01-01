# Proposal

## Why

The project currently offers an evaluator zero public evidence: no visible
CI status (the Woodpecker gate is not linked from the repo), no badges, no
coverage number, no `SECURITY.md`, and the MVP-SCOPE §8 acceptance script
has never been run end-to-end — so the first impression is "untested
pre-alpha", regardless of the 600+ tests the gate actually runs. Before
spreading the word (Show HN, dbt community, design partners), the repo needs
shareable, machine-generated proof: a public green gate, public security
scanning, and a repeatable acceptance report anyone can regenerate.

## What Changes

- **Public CI gate on GitHub Actions** mirroring the Woodpecker test step —
  `uv run ruff check`, `uv run pytest -q`, `uv run pyrefly check` plus
  `docker compose config -q` — so every commit carries a publicly visible
  check. README gains a badge row (CI status, docs build, license).
- **Coverage measurement**: `pytest-cov` joins the dev dependency group
  (dev-only; the closed approved *runtime* list is untouched), reported in
  the CI job summary and uploaded as an artifact. Report-only: no threshold
  enforced yet.
- **Security scanning**: official OpenSSF Scorecard and CodeQL workflows
  (third-party actions SHA-pinned) publishing public results, plus a
  `SECURITY.md` (supported versions + private vulnerability reporting) that
  the Scorecard security-policy check requires.
- **Scripted §8 acceptance with a shareable report**: `scripts/acceptance.sh`
  walks the demo-script steps against a running stack and emits
  `acceptance-report.md` — per-step PASS/FAIL, git SHA, timestamps, evidence
  excerpts. Destructive steps require explicit confirmation.
- **`docs/verification.md`**: what runs where (pre-commit hook, Woodpecker,
  GitHub Actions, scanners) and how to reproduce every report locally —
  linked into the VitePress nav so the docs gate validates it.

## Capabilities

### New Capabilities

- `verification-reporting`: public, reproducible evidence that the software
  passes its gates — CI status, coverage, security scan results, and
  acceptance-run reports.

### Modified Capabilities

- None.

## Impact

- **Code**: `.github/workflows/ci.yml`, `scorecard.yml`, `codeql.yml`;
  `scripts/acceptance.sh`; `SECURITY.md`; `docs/verification.md` (+ VitePress
  nav); README badge row; `pyproject.toml` dev group (+`pytest-cov`, flagged
  dev-tool addition).
- **Specs**: new `verification-reporting`.
- **Unchanged**: `.woodpecker.yml` (the primary gate stays byte-identical to
  the pre-commit hook), CLI contracts, runtime dependency list, test policy
  (unit tests remain deterministic/network-free — the acceptance script is a
  manual pipeline, not a pytest module).
- **Sequences**: independent of the queued changes; unblocks the launch plan
  (design-partner pilots and public announcements cite these reports).
- **Out of scope**: third-party badge/coverage SaaS (no external services
  reading our results), coverage thresholds/ratchets (report first, enforce
  later), changing the docs publication workflow, branch-protection policy
  changes.
