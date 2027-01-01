# Tasks

## 1. Importer mapping core (`src/offtake/dbtcloud_import.py`)

- [x] 1.1 Build the declarative attribute registry (mapped handlers + ignored-metadata set) with the classify-all-keys walk that warns on any unregistered attribute; verify with unit tests covering one mapped, one ignored, and one unknown attribute (unknown → warning naming it, never emitted as a key).
- [x] 1.2 Implement schedule mapping (5-field cron pass-through, `@` shorthand expansion, `schedule.days` → day-of-week encoding with the Cloud day numbering confirmed against the Cloud API docs, manual-only outcomes for disabled/absent/unparseable/interval schedules); verify with unit tests per branch and confirm every emitted schedule passes `parse_job_spec`.
- [x] 1.3 Implement `execute_steps` parsing (`shlex` tokenization, never executed): flag extraction for `--select`/`-s`, `--full-refresh`, and `--target` with precedence over `settings.target_name` plus a conflict warning, first build/run wins, `dbt deps`/`dbt parse` note, custom-command warnings; verify with unit tests for each branch.
- [x] 1.4 Implement deferral, docs, and prod mapping (`run_compare_changes`/`deferring_*` → `defer: true` plus a `compare_changes_flags` warning, `generate_docs` → `docs_refresh: true`, prod target → `apply: true` with select dropped and warnings); verify with tests asserting the emitted prod job is accepted by `parse_job_spec` (the `prod ⇔ apply` pairing).
- [x] 1.5 Implement deterministic serialization (ordered plain dict, `yaml.safe_dump(sort_keys=False)`) and warning emission (`offtake: warning: job '<name>': <attribute>: <outcome>` on stderr, stable order); verify with a byte-identical-output test for repeated runs of the same input and a warning-format test.

## 2. CLI command and file input

- [x] 2.1 Register the `import` command group with the `dbt-cloud-jobs` subcommand in `build_parser()` (`--project`, `--file`, `--cloud-token`, `--cloud-project-id`, `--cloud-url`, `--out`, `--force`); verify `offtake import dbt-cloud-jobs --help` renders and a parser test resolves the documented defaults.
- [x] 2.2 Implement file-input validation and the thin `cmd_*` wrapper (unparseable JSON, non-object/`jobs` not a list, empty `jobs`, duplicate names → stderr message + exit 2 with nothing written; success → file written, warnings allowed, exit 0); verify with `main()`-level tests asserting return codes and output-file absence/presence.
- [x] 2.3 Implement overwrite refusal and `--force` merge (existing file refused without `--force` and left byte-identical; existing file failing `load_job_spec` → exit 2 unchanged; merge upserts by `name`, preserves other jobs, `version`/`project`, and input order; temp file + `os.replace` write); verify with tests covering refusal, invalid-existing, preserved hand-authored job, and byte-identical re-run.
- [x] 2.4 Add the end-to-end strict-validation proof: a fixture export using every attribute named in the spec's mapping table produces a file accepted by `load_job_spec`, where each fixture attribute is covered by either an emitted field or a warning naming it (no silent drops); verify the test passes and fails when an attribute is removed from both paths.

## 3. Secondary fetch input

- [x] 3.1 Implement the Cloud API fetch loader (stdlib `urllib.request`, `Authorization: Bearer`, `--cloud-url` base, exactly-one-source enforcement, fetch/shape failures → exit 2 with nothing written); verify with tests stubbing `urlopen` for success, auth failure, and both/neither-source cases, asserting file and token paths yield identical mapping output.

## 4. Migration runbook (docs)

- [x] 4.1 Write `docs/migrate-from-dbcloud.md` covering the job import command and the artifact step (Cloud Artifacts API download → `offtake artifacts seed-state --project <dir> --file ...`); verify every command shown runs as written against the sample project.
- [x] 4.2 Add the manual environments/secrets checklist (explaining which import warning corresponds to each step), the CI-vendor trigger wiring note, and the verification gate (`offtake ci build` state comparison against the seeded prod manifest before Cloud is decommissioned); verify the doc links from `docs/ci.md`'s seed-state section resolve and the sequence matches docs/ci.md behavior.

## 5. Integration checks

- [x] 5.1 Run the project's verification suite (pytest, ruff, pyrefly) and confirm the new module, CLI tests, and docs checks pass with no regressions in the existing jobspec/CLI suites.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied, then verify the archived result.