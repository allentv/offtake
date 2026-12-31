# Proposal

## Why

The CLI is purely local today: a developer on a workstation cannot reach the
stack's UI API at all, and the tempting shortcuts (handing out session
cookies, long-lived API tokens, or embedding role claims in a token) put
claims-bearing credentials on disk and make revocation and role changes
invisible until re-login. `add-login` authenticates humans in the browser;
this change gives the CLI a first-class, in-network way to act as that
identity — holding identity only, never authorization.

## What Changes

- **`offtake dev login`** — a browser-based flow against the stack that
  builds on the `add-login` OIDC/password seam: the CLI generates a device
  keypair, opens the stack's device-approval page, and on approval registers
  a **device grant** (device_id + public key bound to the authenticated
  identity). The grant is server-stored and revocable. The local proxy/CLI
  persists **only** the device private key and an identity record — never
  tokens with claims, never warehouse or Airflow credentials.
- **`offtake dev up`** — a local agent listening on a **unix socket with
  0600 permissions** (OS-user boundary, in-network only): it authenticates
  incoming requests with device proof-of-possession (signature over the
  request) and forwards them to the stack's ui-api carrying the identity
  reference; the server verifies the device signature against the grant and
  resolves identity→roles **fresh on every request** (role enforcement
  itself is the `add-rbac` hand-off). A 401 from the server (revoked or
  unknown grant) triggers the re-login flow instead of any cached
  authorization.
- **`offtake doctor`** — validates local setup and reports every failing
  check: dbt binary present **and** its version equals the pin the stack
  reports (new small endpoint requirement), `profiles.yml` renders with
  `OFFTAKE_CI_SCHEMA`, `offtake.jobs.yml` passes `parse_job_spec`, the
  device grant is valid, and the artifact store is reachable. Exit codes
  follow the existing 0/1/2 contract (2 = configuration problem).
- **Implicit endpoint resolution for every existing CLI subcommand** via
  the proxy when it is running, with explicit `--endpoint` flag /
  `OFFTAKE_ENDPOINT` env winning over the proxy; the precedence order is
  documented.

Out of scope (explicitly): Stage-2 brokered compile/preview (owned by
`add-develop-preview`), thin-client remote builds (never ratified), and the
daemon-vs-stateless debate (decided: a daemon exists only for
forwarding/tunneling — `doctor` and `dev login` work per-invocation).

### New Capabilities

- `dev-proxy` — developer-to-stack access: device grants, the
  signature-authenticated local proxy, endpoint resolution, the
  stack-reported dbt version pin, and `offtake doctor`.

### Modified Capabilities

- none. `login` (still an in-flight delta in `add-login`) is built upon but
  unchanged; role semantics belong to `add-rbac`, not to this delta.

## Impact

- Affected code: `src/offtake/cli.py` (new `dev login` / `dev up` /
  `doctor` subcommands, endpoint resolution applied to existing
  subcommands), new proxy/agent module, `src/offtake/webapi.py` (device
  grant routes, device-signature verification, identity→roles resolution
  seam, dbt-version-pins endpoint), local state layout (key + identity
  record files with 0600 perms), docs (`install.md`, `ui.md`, new
  `docs/dev-proxy.md`), tests.
- Dependencies on in-flight changes: `add-login` (auth seam the approval
  page sits on), `add-rbac` (identity→roles resolution the server calls per
  request; the proxy never sees roles).
- **Rule amendment (flagged, not silent)**: device keypair generation and
  request signing extend `add-login`'s flagged PyJWT addition to its
  `[crypto]` extra (`cryptography`), amending the stdlib-first line in
  `AGENTS.md` again in this change.
- Contracts honored: exit codes 0/1/2, uniform `{"error":{"code","message"}}`
  envelope, single-tenant scope, no claims-bearing tokens, no multi-tenancy,
  no offline/air-gap behavior.
- Unlocks: `add-develop-preview` (Stage-2 brokered compile/preview routes
  through this proxy), remote-dev workflows generally.