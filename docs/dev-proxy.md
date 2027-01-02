# The dev proxy — device login, local forwarding, `offtake doctor`

One page for the local developer loop: registering this machine through
browser approval (`offtake dev login`), forwarding stack traffic over an
owner-only unix socket (`offtake dev up`), how the CLI picks its endpoint,
how each request proves who it is, and `offtake doctor` to check the whole
setup. Environment variables: [install.md](install.md); the server
endpoints and the approval screen: [ui.md](ui.md); browser sessions and
sign-in methods: [authentication.md](authentication.md).

## The workflow

Prerequisites: a running stack ([install.md](install.md)), Python ≥ 3.15 +
[uv](https://docs.astral.sh/uv/), `dbt-oss` on your PATH (for the local
checks below), and a browser for the approval step.

1. **Register this device** — `offtake dev login` (below) prints an approval
   URL and polls it; approve the request in the stack UI from a signed-in
   browser and the CLI exits 0.
2. **Run the proxy** — `offtake dev up` (below) serves an owner-only unix
   socket that forwards to the stack.
3. **Work through it** — every stack-backed CLI call resolves its endpoint
   through the proxy automatically (no flags needed while it runs) and
   signs itself end-to-end.
4. **Revoke or re-register** — revoke the grant server-side and the next
   signed call gets a 401 with the re-login instruction; `offtake dev
   login` again restores access.

## `offtake dev login`

```bash
uv run offtake dev login                            # endpoint from the precedence below
uv run offtake dev login --endpoint http://localhost:8080
```

- First run generates an RSA keypair, persisted as `device.json` in the
  dev state dir (`OFFTAKE_DEV_STATE_DIR`, default
  `~/.local/state/offtake/dev` — directory 0700, files 0600); later runs
  reuse it.
- Creates a pending device request (`POST /api/auth/device-requests`) with
  the device id, public key, and a `user@host` label, then prints the
  approval URL to stderr — always, before attempting to open a browser, so
  a headless machine can open it by hand.
- Polls `GET /api/auth/device-requests/{request_id}` about once a second
  until a decision lands or the 5-minute request window lapses.
- On approval it writes `identity.json` — exactly `{device_id, subject,
  endpoint, public_key}` — and exits **0**. Denied, expired, unreachable,
  or no endpoint resolved → **2**, with the reason on stderr.

Approval happens in the stack UI at `/devices/approve?request_id=…`,
behind the session guard: sign in first (a signed-out browser is sent to
`/login?next=…` and returns here). The page shows the label and key
fingerprint with Approve / Deny; approving binds the grant to *your*
session subject and audits `device.grant`. When the CLI reached the stack
through the proxy, the printed URL points at the browser-reachable
upstream origin (`OFFTAKE_UPSTREAM`, default `http://localhost:8080`)
instead of the socket.

Local state holds identity only — keypair plus the four-field identity
record. Never tokens, roles, or warehouse credentials.

## `offtake dev up`

```bash
uv run offtake dev up                                   # forward to http://localhost:8080
uv run offtake dev up --upstream http://localhost:8081  # or set OFFTAKE_UPSTREAM
```

- Plain HTTP on `<dev state dir>/proxy.sock` — a **0600 socket in a 0700
  directory, no TCP listener at all**: the OS refuses connections from any
  other user.
- Forwards method, path + query, body, and headers verbatim to the
  upstream; on the way back it drops hop-by-hop headers (RFC 9110 §7.6.1)
  and re-frames the body with `Content-Length`.
- An unreachable or invalid upstream answers the uniform envelope:
  `502 {"error": {"code": "upstream_error", "message": "…"}}`.
- Ctrl-C exits **0** and removes the socket; a stale socket left by a crash
  is replaced on the next start.
- While it runs, endpoint resolution finds it automatically — same-machine
  traffic travels over the socket instead of TCP.

`OFFTAKE_PROXY_SOCKET` relocates the socket: an absolute path wins over
`<dev state dir>/proxy.sock`; a relative value is ignored (it would depend
on the cwd, so it wins nothing).

## What routes through the proxy

Every stack-backed CLI call resolves its endpoint (table below); a
`unix://` resolution makes the CLI's urllib transport carry the request
over the socket, and the proxy copies it upstream unchanged. Affected:
`offtake dev login`, `offtake doctor`, `offtake ci run` / `ci build` (the
topology probe, delegated execution, `--via api` state fetch),
`offtake ci report --run`, `offtake artifacts push --via api`,
`offtake artifacts seed-state --via api`, and `offtake develop compile` /
`develop preview` ([develop.md](develop.md)).

The proxy is a transport, not an identity: it signs nothing and holds no
credentials. Signatures are made by the CLI and verified by the stack,
end to end (below).

## Endpoint precedence

| Tier | Source | Notes |
|---|---|---|
| 1 | `--endpoint` flag | wins outright on the subcommands that take it (`ci run`, `ci build`, `ci report`, `artifacts push`, `artifacts seed-state`, `dev login`, `doctor`, `develop compile`, `develop preview`) |
| 2 | `OFFTAKE_ENDPOINT` env | no flag given |
| 3 | a running `offtake dev up` | flag and env unset, and a connect to `<dev state dir>/proxy.sock` (itself `OFFTAKE_DEV_STATE_DIR`, default `~/.local/state/offtake/dev`, or the `OFFTAKE_PROXY_SOCKET` override) succeeds → endpoint becomes `unix://<percent-encoded socket path>` |
| 4 | none | the subcommand behaves exactly as local-only — no behavior or exit code changes (the `develop` subcommands are the exception: with no endpoint they report the configuration problem on stderr and exit 2 — [develop.md](develop.md)) |

Two rules sit beside the table:

- **The direct API base is separate.** An explicit `--api-url` flag or
  `OFFTAKE_API_URL` env selects the API base directly and outranks the
  resolved endpoint — CI's documented transport never goes through the
  proxy ([ci.md](ci.md)). With neither set, the resolved endpoint fills
  that default, then `http://localhost:8080`.
- **A flag beats the env, the env beats a live proxy**, and with none of
  the three the subcommand stays local-only.

## How requests prove who they are

- **Identity lives locally, authorization lives server-side.** The state
  dir carries the keypair and the identity record — nothing permissioned.
  The grant (`device_id` → public key + subject) lives in the stack's
  `OFFTAKE_DEVICES_FILE` store.
- With `identity.json` present and `OFFTAKE_TOKEN` unset, every
  stack-bound CLI request carries `X-Offtake-Device-Id` +
  `X-Offtake-Device-Auth`: an RS256 JWT over exactly `{device_id, method,
  path, body_sha256, ts}` (path = path + query; freshness ±30 s). A bearer
  `OFFTAKE_TOKEN`, when set, is used instead — and wins server-side too.
- The stack verifies the signature against the grant's stored public key,
  checks every claim against the request it actually received (a modified
  method, path, or body fails verification), and resolves the subject's
  **roles fresh from the role store on each request** — the grant carries
  no permissions, and nothing is cached.
- A rejected grant answers 401, and the CLI relays the stack's
  instruction once on stderr before exiting **2**:

  ```text
  offtake: the stack rejected this device's grant (401) — run `offtake dev login` to re-register it
  ```

  Never a retry — re-login is the only path back.

### Revoking a device

`GET /api/auth/devices` lists your own grants (revoked ones stay so you
can see why you were cut off); `DELETE /api/auth/devices/{device_id}`
kills one — your own always, anyone's with admin, idempotent, audited as
`device.revoke` ([ui.md](ui.md) for both). Approving a re-registration of
the same device id upserts the grant — new key, revocation cleared — so
`offtake dev login` restores access after a revoke.

## `offtake doctor`

```bash
uv run offtake doctor                                          # project from --project/OFFTAKE_PROJECT_DIR (default .)
uv run offtake doctor --endpoint http://localhost:8080 --project examples/sample_project
```

All six checks always run — no fail-fast — one line each:

```text
ok    <name> — <detail>
FAIL  <name> — <detail> (config|runtime)
```

| Check | What it means | Fix when it fails |
|---|---|---|
| `dbt present` | `dbt --version --output json` runs and yields a version | install dbt — the stack ships `dbt-oss==2.0.15` — or fix PATH |
| `dbt version matches the stack pin` | `GET /api/version`'s `dbt_version` (env `OFFTAKE_DBT_VERSION`, compose default `2.0.15`, pinned to `dbt-oss==2.0.15` in the runner/airflow images) equals the local version | no endpoint → pass `--endpoint`, set `OFFTAKE_ENDPOINT`, or run `offtake dev up`; mismatch → install the pinned version locally (or set `OFFTAKE_DBT_VERSION` to your local version when the stack is yours) |
| `profiles render` | the existing profiles renderer produces non-empty output with `OFFTAKE_CI_SCHEMA=offtake_ci_0` set | the detail names the render error — fix the inputs it reports |
| `job spec parses` | `<project>/offtake.jobs.yml` parses via the job-spec parser | the detail names the file and the error — fix the YAML |
| `device grant` | a signed `GET /api/jobs` against the resolved endpoint is accepted | no identity → `offtake dev login`; no endpoint → as in check 2; 401 (grant unknown or revoked) → `offtake dev login` again; a 403 counts as **pass** — the signature verified, that role just lacks permission for the guarded route |
| `artifact store reachable` | `s3://…` root → `head_bucket`; a local root → directory + writability probe | unreachable → fix credentials (`AWS_*` / `OFFTAKE_RUSTFS_*`), bucket existence, or path permissions |

**Exit codes:** `0` — every check passed; `2` — any configuration problem
(config beats runtime regardless of order); `1` — only when a check's own
execution failed at runtime and nothing else is a config problem, e.g. an
endpoint that was given but is unreachable or answers HTTP 500.

Real output **without a running stack** — `uv run offtake doctor --project
examples/sample_project`:

```text
ok    dbt present — dbt 2.0.8 (/home/allen/.local/bin/dbt)
FAIL  dbt version matches the stack pin — no stack endpoint could be resolved (set --endpoint or OFFTAKE_ENDPOINT, or run offtake dev up) (config)
ok    profiles render — profiles.yml renders with OFFTAKE_CI_SCHEMA=offtake_ci_0
ok    job spec parses — examples/sample_project/offtake.jobs.yml — 3 job(s) parsed
FAIL  device grant — no device identity — run offtake dev login (config)
ok    artifact store reachable — local artifact store volumes/artifacts is writable
```

Exit 2: both failures are configuration problems — no endpoint resolved
and no device identity — which is exactly what a fresh clone without a
running stack reports.
