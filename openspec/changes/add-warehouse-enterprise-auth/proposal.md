# Proposal

## Why

Every server warehouse Offtake supports authenticates with a long-lived
secret planted in the environment: Databricks PAT (`OFFTAKE_DB_TOKEN`),
BigQuery service-account keyfile, Postgres/Redshift/Snowflake passwords.
That path was explicitly deferred twice —
`openspec/changes/archive/2027-01-01-add-databricks-warehouse/proposal.md:75`
("Out of scope: … OAuth/M2M") and the sibling
`openspec/changes/add-multi-warehouse-selection/design.md:31`
("OAuth, M2M, workload identity, or key rotation … deferred") — and it is
exactly what blocks security review of a self-hosted dbt alternative:
operators want M2M client credentials, cloud workload identity, and
key-pair auth, with rotation that never requires editing a profile.

Feasibility is verified, not assumed: this session probed the very artifact
`runner/Dockerfile:17` pins (`dbt-oss==2.0.15`, `dbt debug` against the
cached wheel) and the adapters accept these methods today — Databricks
`auth_type: oauth` (client-credentials exchange attempted over the wire),
BigQuery `method: oauth` (ADC) and `oauth-secrets` (bring-your-own token),
Redshift `method: iam` (AWS credential chain reached STS), Snowflake
`method: keypair` and `method: workload_identity` (providers
`AWS|AZURE|GCP|OIDC`). The package SBOM
(`dbt_oss-2.0.15.dist-info/sboms/dbt-sa-python.cyclonedx.json`) shows AWS
auth ships as bundled native code (`aws-sdk-sts`, `aws-sigv4`; no
`botocore`/`boto3`), so **the runner image needs no new packages**.

## What Changes

- **New selector `OFFTAKE_DB_AUTH_METHOD`** (one more `OFFTAKE_DB_*`
  variable, following the convention `profiles.py:41-55` establishes):
  unset → each type renders exactly what it renders today (byte-identical);
  set → must be one of the selected type's methods — `pat`/`oauth`
  (databricks), `service-account`/`oauth`/`oauth-secrets` (bigquery),
  `database`/`iam` (redshift), `keypair`/`workload_identity` (snowflake) —
  names taken verbatim from the adapters' own validation messages so error
  text and adapter vocabulary agree.
- **Per-method environment contract**: reuse `OFFTAKE_DB_TOKEN` where the
  method needs a bearer token; add `OFFTAKE_DB_CLIENT_ID`/`_CLIENT_SECRET`
  (Databricks OAuth M2M), `OFFTAKE_DB_CLUSTER_ID`/`_REGION`/`_IAM_PROFILE`
  (Redshift IAM), `OFFTAKE_DB_PRIVATE_KEY_PATH`/`_PRIVATE_KEY_PASSPHRASE`
  (Snowflake key-pair), `OFFTAKE_DB_WORKLOAD_IDENTITY_PROVIDER`/`_WORKLOAD_IDENTITY_ENTRA_RESOURCE`
  (Snowflake workload identity). Names mirror the profile fields the
  adapters verifiably read, prefixed `OFFTAKE_DB_` like every existing one.
- **Fail-early matrix keyed by (type, method[, provider])**: incomplete
  configuration fails before any build starts with one configuration error
  naming *every* missing variable (exit 2 on the CLI path), and an unknown
  method fails naming the variable and the type's accepted values — the
  same contract unknown warehouse types already hold
  (`openspec/specs/warehouse-config/spec.md`).
- **Rotation / short-lived credentials**: a build started with an expired
  or revoked credential fails at its first connection attempt — before any
  warehouse statement executes — with the standard build-failure exit (1),
  leaving the previously persisted manifest/state intact
  (`src/offtake/cli_ci.py:117-122` returns before artifact persistence);
  exchange-based methods (oauth/iam/workload-identity) mint a fresh token
  per connection inside the adapter, so rotation lands on the next build
  with no Offtake-side token handling.
- **The BigQuery `method` decision is revisited**: sibling design D3
  hard-coded `service-account` *because* a second method would double the
  fail-early matrix; this change makes `method` configurable on purpose,
  with one static required-set per (type, method) so the "unset → error
  names it" contract stays exact (see design.md D2).
- **No new Python dependencies** — the closed approved list
  (`AGENTS.md:102`) is untouched: the adapters perform every token
  exchange inside the runner; Offtake only renders fields.

## Capabilities

### New Capabilities

_None._

### Modified Capabilities

- `warehouse-config` — the four server-warehouse selection requirements
  (databricks in the main spec; bigquery/redshift/snowflake from the
  sibling's pending delta) gain per-type authentication-method selection
  with method-scoped fail-early sets, plus new requirements validating the
  method variable itself, pinning byte-identical renderings when it is
  unset, and defining clean failure on expired or rotated credentials.

## Impact

- **Depends on `add-multi-warehouse-selection`**: its three builders,
  `WAREHOUSE_TYPES` entries, and delta requirements must land first; this
  change's MODIFIED blocks copy that delta's requirement headers and
  scenarios verbatim and extend them. It also lifts that change's
  Non-Goals deferral and the archived `add-databricks-warehouse` PAT
  deferral.
- **Code**: `src/offtake/profiles.py` (auth-method resolution + per-method
  required sets inside the existing `*_output()` builders; watch the
  500-line budget together with the sibling — split into a sibling module
  *before* crossing, per AGENTS.md), `examples/sample_project/profiles.yml`
  (new gated field lines; `env_var('OFFTAKE_DB_TOKEN')` needs a default so
  M2M renders without it), `tests/test_profiles.py`.
- **Runner**: **no image change** — every method was exercised with
  `dbt debug` against `dbt-oss==2.0.15` itself; no adapter, driver, or
  library install is needed (verified SBOM + live probes).
- **Configuration plumbing**: `docker-compose.yml` and
  `charts/offtake/values.yaml` + templates pass the new `OFFTAKE_DB_*`
  variables; Snowflake's `OFFTAKE_DB_PRIVATE_KEY_PATH` needs a mount the
  same way the sibling's keyfile does (its D6).
- **Docs**: `docs/architecture.md`, `docs/ci.md`, `docs/install.md`,
  `docs/kubernetes.md`, `docs/migrate-from-dbcloud.md` — the five files
  that already document `OFFTAKE_WAREHOUSE_TYPE`.
- **Out of scope**: BigQuery `external-oauth-wif` (adapter requires an
  Entra-only `token_endpoint` mapping — verified: `Supported types:
  entra`), Snowflake `snowflake_oauth`/`programmatic_access_token`
  (adapter demands a pre-minted token or is another long-lived PAT),
  interactive `sso` methods, Redshift explicit `access_key_id` keys,
  Azure-Databricks flows (not reachable in this build — probes fall back
  to PAT), Postgres/DuckDB auth, and any Offtake-side credential
  exchange (would need a flagged dependency amendment).
