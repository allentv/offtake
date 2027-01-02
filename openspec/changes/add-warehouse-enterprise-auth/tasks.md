# Tasks

> Prerequisite: `add-multi-warehouse-selection` lands first — its
> builders, `WAREHOUSE_TYPES` entries, and delta requirements this
> change MODIFIES must exist before 1.x starts.

## 1. Authentication-method rendering

- [ ] 1.1 Add `OFFTAKE_DB_AUTH_METHOD` resolution next to
  `warehouse_type()` — accepted values per type (design D1), unknown
  value for a server type fails with a configuration error naming the
  variable and the type's accepted values, inert for
  `duckdb`/`postgres` — and verify with unit tests for every accepted
  value, one unknown-value error per type, and the DuckDB/Postgres
  inertness case.
- [ ] 1.2 Extend the Databricks builder with `pat` (default, existing
  required set) and `oauth` (`OFFTAKE_DB_CLIENT_ID` +
  `OFFTAKE_DB_CLIENT_SECRET`, no `OFFTAKE_DB_TOKEN`) rendering
  `auth_type: oauth` with `client_id`/`client_secret` and no `token`
  field — and verify render assertions for both methods plus one
  fail-early test naming every missing OAuth variable at once.
- [ ] 1.3 Extend the BigQuery builder so `method` renders the selected
  `service-account`/`oauth`/`oauth-secrets` with per-method required
  sets (`OFFTAKE_DB_KEYFILE` / none / `OFFTAKE_DB_TOKEN`) — and verify
  render assertions per method (no `keyfile` under `oauth`, no `token`
  under `oauth`) and the fail-early error text for each missing set.
- [ ] 1.4 Extend the Redshift builder with `database` (default,
  existing set) and `iam` (`OFFTAKE_DB_CLUSTER_ID` +
  `OFFTAKE_DB_REGION`, optional `OFFTAKE_DB_IAM_PROFILE` rendering
  `iam_profile: ''`, no `password`) — and verify render assertions
  plus fail-early tests naming both missing IAM variables.
- [ ] 1.5 Extend the Snowflake builder with `keypair`
  (`OFFTAKE_DB_PRIVATE_KEY_PATH`, optional
  `OFFTAKE_DB_PRIVATE_KEY_PASSPHRASE`) and `workload_identity`
  (`OFFTAKE_DB_WORKLOAD_IDENTITY_PROVIDER` validated against
  `AWS|AZURE|GCP|OIDC`, `OFFTAKE_DB_TOKEN` additionally required for
  `OIDC`, optional
  `OFFTAKE_DB_WORKLOAD_IDENTITY_ENTRA_RESOURCE`) — and verify render
  assertions (no `password`) and fail-early tests including an invalid
  provider value named in the error.
- [ ] 1.6 Pin the byte-identical guard: with `OFFTAKE_DB_AUTH_METHOD`
  unset each of the four types renders its pre-change dict, and the
  explicit default values (`pat`, `service-account`, `database`) are
  accepted — and verify by asserting the unset renderings equal the
  existing golden outputs while all prior test assertions still pass
  unchanged.
- [ ] 1.7 Keep the CLI exit-code contract: method-related
  configuration errors exit 2 on the CLI path — and verify by extending
  the existing exit-2 test with an unknown-method case.

## 2. Sample profile template

- [ ] 2.1 Add one gated inline-if line per new field to
  `examples/sample_project/profiles.yml` (`auth_type`, `client_id`,
  `client_secret`, `cluster_id`, `region`, `iam_profile`,
  `private_key_path`, `private_key_passphrase`,
  `workload_identity_provider`, `workload_identity_entra_resource`)
  and give `token` an `env_var` default so OAuth-method builds parse
  with `OFFTAKE_DB_TOKEN` unset — and verify each new line's gate with
  a YAML parse of the file plus a check that inactive types still
  render inert empties.
- [ ] 2.2 Update the profile's header comment to document the new
  variable and its per-type accepted values — and verify the comment
  matches the design D1 table exactly (values and variable names).

## 3. Environment plumbing and docs

- [ ] 3.1 Pass `OFFTAKE_DB_AUTH_METHOD` and the new per-method
  variables through `docker-compose.yml` to the runner and DAG
  services — and verify `docker compose config -q` passes and the
  variables appear in the runner service.
- [ ] 3.2 Pass the same variables through `charts/offtake/values.yaml`
  and its templates from the existing Secret — and verify
  `helm template charts/offtake` renders them and the CI chart lint
  stays green.
- [ ] 3.3 Wire the Snowflake private-key mount so
  `OFFTAKE_DB_PRIVATE_KEY_PATH` resolves inside the runner container
  (compose volume + chart mount, the sibling's D6 pattern) — and
  verify `docker compose config -q` shows the file where the path
  points.
- [ ] 3.4 Document every method — accepted `OFFTAKE_DB_AUTH_METHOD`
  values per type, required vs. optional variables, rendered fields,
  rotation/expiry behavior, and the BigQuery ADC note — in
  `docs/architecture.md`, `docs/ci.md`, `docs/install.md`,
  `docs/kubernetes.md`, and `docs/migrate-from-dbcloud.md` — and
  verify `mise run docs-build` passes with no dead links.

## 4. Integration checks

- [ ] 4.1 Run `uv run ruff check && uv run pytest -q && uv run pyrefly
  check` and verify 0 errors / all tests pass, including the
  500-line budget for `profiles.py` and `test_profiles.py` (apply
  design D6's split first if the combined change would cross it).
- [ ] 4.2 Run `openspec validate add-warehouse-enterprise-auth --strict`
  and `openspec validate --specs`, and verify both pass with no
  archive-ordering INFO left once the sibling is archived.
- [ ] 4.3 For every (type, method) row of design D1, run `dbt debug`
  against a minimal profile inside the runner image
  (`docker compose run --rm runner`) and verify the adapter loads and
  fails only on unreachable/absent credentials — with the expected
  messages (ADC missing for `bigquery` `oauth`, STS chain for
  `redshift` `iam`, attestation for `snowflake` `workload_identity`,
  client-credentials exchange for `databricks` `oauth`).

## Workflow follow-up

- On explicit user instruction: `openspec archive
  add-warehouse-enterprise-auth --yes` (only after
  `add-multi-warehouse-selection` is archived, re-copying its
  requirement headers and scenario names if it changed them), then
  `openspec validate --specs`, commit in logical groups (impl / docs /
  sync / archive) with the pre-commit gate green, and push.
