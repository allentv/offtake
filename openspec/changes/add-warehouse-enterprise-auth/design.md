# Design

## Context

`src/offtake/profiles.py` is the single chokepoint: `warehouse_type()`
validates `OFFTAKE_WAREHOUSE_TYPE` against `WAREHOUSE_TYPES`
(`profiles.py:39`), `server_output()` dispatches to one `*_output()`
builder per type (`profiles.py:127`), and each builder raises one
`ProfileError` naming *every* unset required variable
(`profiles.py:115` shows the contract for Databricks). Server outputs
carry connection fields only — no `path`, no `schema` — and the sample
profile (`examples/sample_project/profiles.yml`) renders one inline-if
per field, inactive types producing inert empties.

**Dependency**: this change builds on `add-multi-warehouse-selection`,
which adds the `bigquery`/`redshift`/`snowflake` builders, dispatch, and
three delta requirements this change MODIFIES (their headers and
scenarios are copied verbatim from that delta). It lifts the deferrals
recorded in `add-databricks-warehouse` proposal (out of scope: OAuth/M2M)
and that sibling's Non-Goals (OAuth, M2M, workload identity, key
rotation). The archived change's PAT-only Databricks contract lives in
the main spec today (`openspec/specs/warehouse-config/spec.md`).

Feasibility was established by probing the exact artifact
`runner/Dockerfile:17` pins — `dbt-oss==2.0.15` — with `dbt debug` and
its own `dbt man --schema profile` schema dump, per method below; no
adapter or library install is involved.

## Goals / Non-Goals

**Goals:**

- An operator selects a non-password auth method per warehouse purely
  from environment; unset configuration renders byte-identical to today.
- Incomplete or invalid method configuration fails before any build
  starts, naming every missing variable or the accepted values (exit 2).
- Rotation and short-lived credentials behave predictably: expired at
  start → clean failure before any statement; exchange-based methods
  hold no long-lived access token in the environment at all.
- Runner image unchanged; closed Python dependency list unchanged.

**Non-Goals:**

- BigQuery `external-oauth-wif` (adapter requires an Entra-only
  `token_endpoint` mapping — probed: `Supported types: entra`), Snowflake
  `snowflake_oauth` / `snowflake_oauth_jwt` (adapter demands a
  pre-minted `token` even with client credentials — probed), Snowflake
  `programmatic_access_token` (another long-lived token in the env —
  the very thing this change removes), interactive `sso` methods,
  Redshift explicit `access_key_id`/`secret_access_key`, Azure-Databricks
  flows (not reachable in this build — probes with
  `auth_type: azure-*` silently fall back to PAT).
- Any credential exchange inside Offtake (would need a flagged
  dependency amendment to AGENTS.md's closed list).
- Postgres/DuckDB auth, warehouse-specific dbt config, secret-manager
  integration (env passthrough only, as today).

## Decisions

### D1: One selector, `OFFTAKE_DB_AUTH_METHOD`, whose values are the adapters' own method vocabulary

| type | unset renders (byte-identical) | accepted values when set | method field | per-method required env (beyond the type's connection base) |
| --- | --- | --- | --- | --- |
| `databricks` | PAT: `token` | `pat`, `oauth` | `auth_type: pat` / `auth_type: oauth` | unset/`pat`: `OFFTAKE_DB_TOKEN`; `oauth`: `OFFTAKE_DB_CLIENT_ID`, `OFFTAKE_DB_CLIENT_SECRET` |
| `bigquery` | `method: service-account`, `keyfile` | `service-account`, `oauth`, `oauth-secrets` | `method` | default: `OFFTAKE_DB_KEYFILE`; `oauth`: none (ADC); `oauth-secrets`: `OFFTAKE_DB_TOKEN` |
| `redshift` | password fields, no `method` | `database`, `iam` | — / `method: iam` | default: `OFFTAKE_DB_PASSWORD`; `iam`: `OFFTAKE_DB_CLUSTER_ID`, `OFFTAKE_DB_REGION`, optional `OFFTAKE_DB_IAM_PROFILE` (renders `iam_profile: ''` → default AWS chain) |
| `snowflake` | password fields, no `method` | `keypair`, `workload_identity` | `method` | default: `OFFTAKE_DB_PASSWORD`; `keypair`: `OFFTAKE_DB_PRIVATE_KEY_PATH` (+ optional `OFFTAKE_DB_PRIVATE_KEY_PASSPHRASE`); `workload_identity`: `OFFTAKE_DB_WORKLOAD_IDENTITY_PROVIDER` ∈ `AWS|AZURE|GCP|OIDC` (+ `OFFTAKE_DB_TOKEN` when `OIDC`, optional `OFFTAKE_DB_WORKLOAD_IDENTITY_ENTRA_RESOURCE`) |

Connection bases are unchanged: sibling D1's required sets minus the
credential variable the method replaces (Redshift `iam` keeps
`HOST`/`NAME`/`USER`; Snowflake methods keep
`ACCOUNT`/`WAREHOUSE`/`NAME`/`USER`, `ROLE` optional).

**Alternative:** presence-based inference (if `OFFTAKE_DB_CLIENT_SECRET`
is set, infer M2M) — rejected: fail-early cannot name a *missing*
counterpart without a declared intent, and inference silently changes
method when an operator adds one variable; the explicit selector mirrors
`OFFTAKE_WAREHOUSE_TYPE`'s unknown-value error exactly.

Note the deliberate asymmetries, all adapter-verified: Snowflake rejects
`method: password` outright (`Configuration Error: Profile has
unsupported authentication method password`), so its default exists
only as "unset"; Redshift accepts `database` explicitly and Databricks
`pat` explicitly (both probed), so both are accepted values that render
identically to unset-plus-field. Every other value is rejected by our
fail-early *before* the adapter would see it.

### D2: BigQuery's `method` becomes configurable — revisiting the sibling's D3 head-on

The sibling fixed `method` to `service-account` *because* "every extra
method multiplies the fail-early matrix" and OAuth was deferred. That
was the right call for a change shipping one method per type. This
change exists precisely to un-defer the methods, so the matrix problem
is solved where it lives: the required set becomes a function of
`(type, method[, provider])` — still **one static set per row**, so
"unset → one error naming every missing variable" stays exact, and each
row gets one render test and one fail-early test. The rejected
alternative in D3 (exposing `method` "rejected") is thereby overturned
deliberately, not incidentally: `service-account` remains the default
byte-identical path, so nothing about the sibling's shipped behavior
changes.

### D3: Validation order and error shapes mirror `warehouse_type()`

Resolve type first (unchanged), then method, then the required set:
an unknown method fails with the standard configuration error naming
`OFFTAKE_DB_AUTH_METHOD` and the type's accepted values — the same
shape the unknown-type error uses — and provider values are validated
against `AWS|AZURE|GCP|OIDC` at the same point (the adapter would
otherwise only say `workload_identity_provider must be set to one of
the following values ... OIDC, AZURE, GCP, AWS` at connect time).
Missing variables across base and method sets are collected into the
existing single `ProfileError` (`, `.join contract,
`profiles.py:115`). `OFFTAKE_DB_AUTH_METHOD` is inert for
`duckdb`/`postgres` — consistent with every other `OFFTAKE_DB_*`
variable being ignored by types that don't use it, so a shared `.env`
cannot break DuckDB builds.

### D4: Rendering rules — unset is byte-identical, set is explicit

`OFFTAKE_DB_AUTH_METHOD` unset → each builder returns exactly today's
dict (guard requirement + existing golden assertions must pass
unchanged). Set → the method field renders explicitly with the value
the adapter verifiably accepts (`auth_type: pat|oauth` for Databricks —
both probed; `method:` for the other three). Builders keep emitting
connection fields only; `schema` continues to come from the sample
profile's env line as it does for every server type today. The sample
profile gains one gated line per new field (the existing inline-if
pattern), and `token`'s line needs a default (`env_var('OFFTAKE_DB_TOKEN', '')`)
so an OAuth-method build parses with the variable genuinely unset.

### D5: Feasibility is proven by probe, not unit test

Deterministic tests stay render-only per AGENTS.md (no network, no dbt
binary): rendered dict + fail-early text per (type, method) row. The
connection-stage proof runs per row inside the real image
(`dbt debug` in `docker compose run --rm runner`), recorded as a task —
same pattern as the sibling's D4. Probe evidence this design rests on
(dbt-oss 2.0.15, this session):

- Databricks `auth_type: oauth` + client id/secret, no token → adapter
  performed the OIDC client-credentials exchange
  (`could not lookup provider details: 400 Bad Request ...`) — and
  `auth_type: oauth` without `client_id` fails serde
  (`missing field client_id`).
- BigQuery: `Missing required field 'keyfile' for method
  'service-account'`; `method: oauth` → ADC
  (`could not find default credentials`); `oauth-secrets` + `token`
  reaches the Google API; unknown value → `Unknown or unimplemented
  authentication method ... for BigQuery`.
- Redshift: `method: iam` requires `iam_profile` + `cluster_id` +
  `region` (serde) and no `password`; empty `iam_profile` reaches the
  AWS chain (`deadline exceeded: get Redshift credentials`); unknown →
  `Unsupported auth method ... Try 'database' or 'iam' instead`.
- Snowflake: `keypair` validates `private_key_path`
  (`Private key file not found`); `workload_identity` accepts
  `AWS|AZURE|GCP|OIDC` (each reaching its attestation path); `OIDC`
  requires a JWT in `token`; `password` as an explicit value is
  rejected.
- Package SBOM lists `aws-sdk-sts`/`aws-sigv4` native crates and no
  `botocore`/`boto3` — Redshift IAM needs no extra image package;
  every other method is plain HTTP.

### D6: File budgets are watched, with a pre-agreed split point

With the sibling, `profiles.py` heads past ~360 lines; this change adds
method resolution and per-method required sets (~90–120 lines) and
`tests/test_profiles.py` gains a case per matrix row. If the combined
file would cross the 500-line budget (AGENTS.md, enforced by
`tests/test_file_lengths.py`), the per-type builders **and** the method
matrix move into a sibling module (`src/offtake/warehouse_outputs.py`)
in this change, before crossing — the split the sibling already
pre-registered for a fourth warehouse.

## Risks / Trade-offs

- [Sibling rewrites its three requirements before archiving → my
  MODIFIED headers/scenarios mismatch at archive time (the current
  `validate --strict` INFO on BigQuery documents the ordering)] →
  dependency stated in proposal and Context; at apply time re-copy the
  headers and scenario names from the sibling's then-current delta.
- [Ten (type, method) rows is a real fail-early matrix] → D1's table is
  the single source; one render test + one missing-variable test per
  row; the guard requirement pins all defaults.
- [`bigquery` `oauth` succeeds or fails on runner environment ADC,
  which fail-early cannot see] → docs row + `dbt debug` integration step
  surface `could not find default credentials` explicitly instead of a
  generic connect error.
- [Snowflake's default method cannot be named (`password` rejected by
  the adapter)] → our fail-early rejects `password` with the accepted
  list before the adapter sees it; docs state "unset = password".
- [New file mounts (`OFFTAKE_DB_PRIVATE_KEY_PATH`, existing
  `OFFTAKE_DB_KEYFILE`) are operational surface] → same wiring the
  sibling's D6 established: compose volume + chart mount + docs row in
  the change itself, never left to discovery at 2 a.m.
- [A bring-your-own token (`oauth-secrets`, Snowflake OIDC) can expire
  mid-build] → spec scopes the clean-failure guarantee to builds
  *started* with an invalid credential; docs state the token must
  outlive the build; exchange-based methods mint per connection and are
  unaffected.
- [`auth_type: azure-*` silently falls back to PAT in this build] →
  excluded from the accepted set; our fail-early names the accepted
  values instead of letting the adapter quietly demand a token.

## Migration Plan

Pure addition behind one variable: unset `OFFTAKE_DB_AUTH_METHOD`
renders byte-identical profiles, so deploy is the normal image/config
rollout with no migration step; compose/chart changes only widen the
environment passthrough. Rollback = revert the commit; no stored state
or artifact format changes (D7 untouched).

## Open Questions

None — method vocabulary, required sets, and image feasibility were all
settled by the probes recorded in D5.
