# The develop loop — server-side compile, preview, freshness

One page for the bounded develop loop: three POST endpoints that compile one
node, preview its rows, or refresh source freshness **inside the stack**, with
stack-side warehouse credentials, landing in the caller's own dev workspace.
Roles and the guard: [authorization.md](authorization.md); sign-in:
[authentication.md](authentication.md); how the CLI picks its endpoint:
[dev-proxy.md](dev-proxy.md); environment variables:
[install.md](install.md).

This is the ratified, narrow exception to the remote-execution non-goal
([MVP-SCOPE.md §4](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md)):
compile / preview / freshness only — no remote builds, no runs, no arbitrary
commands, ever.

## The endpoints

All three are POST-only under `/api/develop/*` and demand `run-dev`
(developer or higher — [authorization.md](authorization.md)). dbt's own
outcomes are **data**: a failed compile or query answers `200` with
`{"ok": false, "errors": [{"node", "message"}, …]}`. The uniform error
envelope (`{"error": {"code", "message"}}`) is reserved for validation, auth,
timeout, and transport failures.

| Endpoint | Body | Success (200) | Failure codes |
|---|---|---|---|
| `POST /api/develop/compile` | `{"select": "<node>"}` | `{"ok": true, "select", "node", "environment", "compiled_sql", "duration_seconds"}` — dbt compile errors → `{"ok": false, "select", "errors", "duration_seconds"}` | 400 `invalid_request` / `invalid_selector`, 401 `unauthorized`, 403 `forbidden`, 404 `not_found`, 405 `method_not_allowed`, 413 `request_too_large`, 504 `execution_timeout` |
| `POST /api/develop/preview` | `{"select": "<node>", "limit"?}` (`limit` default 100) | `{"ok": true, "select", "node", "environment", "rows", "row_count", "limit", "truncated", "duration_seconds"}` — query errors → `{"ok": false, "select", "errors", "duration_seconds"}` | same set |
| `POST /api/develop/freshness` | `{}` or `{"select": "<source>"}` | `{"ok": true, "results": [{"source", "status"}], "duration_seconds"}`, `status` ∈ `pass` / `warn` / `error` — dbt failures → `{"ok": false, "errors", "duration_seconds"}` | same set |

A well-formed `select` that matches no manifest node is `404 not_found` with
**nothing executed**. The path itself is closed beyond these three:
`POST /api/develop/build` (or any other method or path) is a plain
`404 not_found`.

## Bounds

Every bound is enforced server-side, regardless of what the client sends:

| Bound | Value | On violation |
|---|---|---|
| Request body | ≤ 64 KiB | 413 `request_too_large` |
| Body fields | only `select` and `limit` — no identity, target, environment, or credential fields exist | 400 `invalid_request`, before any execution |
| Selector | one exact manifest node/source name: `^[A-Za-z_][A-Za-z0-9_.-]*$`, ≤ 256 chars — never SQL, selection expressions (`tag:daily+`, `state:modified+`), flags, or command text | 400 `invalid_selector`; well-formed but unknown → 404 `not_found`, nothing executed |
| `limit` | integer 1–1000, default 100 | 400 `invalid_limit`, before any execution |
| Preview response | ≤ 1 MiB — rows are dropped from the tail until the payload fits; `truncated: true` and `row_count` = rows actually returned | — |
| Timeouts | compile 60 s, preview 120 s, freshness 120 s; the dbt process group is killed on expiry | 504 `execution_timeout` |
| Concurrency | at most one execution per identity at a time, and at most 2 across all identities (`OFFTAKE_DEVELOP_SLOTS`) | same-user requests wait inside their own timeout window; they never overlap |

Per-identity serialization is not a throttle — it is the DuckDB single-writer
safety property: one writer per warehouse file, so two concurrent previews
against the same dev workspace would contend on the file's lock. Different
identities hold different locks and run in parallel.

## Authorization

Each request resolves its principal **fresh from server state** — session,
machine credential, or device-signed proxy identity — and requires the
`developer` role at minimum (permission `run-dev`):

- No recognizable credential → `401` envelope (`unauthorized`), no execution.
- Authenticated but below `developer` (e.g. `viewer`) → `403` envelope
  (`forbidden`), no execution.
- A role change applies to the subject's very next request — no re-login, no
  cached claims.

Details of the roles and the fail-closed guard: [authorization.md](authorization.md).

## The caller's own dev workspace

Execution always happens under the **authenticated principal's own identity**,
applied through the `OFFTAKE_DEV_USER` seam, so dbt resolves to workspace
`dev-<user>` — the caller's own DuckDB file and schema. Every success payload
reports the `environment` it used (e.g. `"dev-alice"`). A request cannot select
another user's workspace, the shared environment, or prod: any extra field is
`invalid_request`, and the identity is never taken from the body.

Warehouse credentials stay server-side (stack-side env only) — clients send
none, and the CLI sends none. The shared and prod warehouse files are
structurally unreachable from these endpoints.

## CLI

Two thin HTTP callers of the same endpoints — same JSON, printed verbatim:

```bash
uv run offtake develop compile --select orders
uv run offtake develop preview --select orders --limit 50
```

- Endpoint precedence is the documented one
  ([dev-proxy.md](dev-proxy.md#endpoint-precedence)): `--endpoint` flag →
  `OFFTAKE_ENDPOINT` env → a running `offtake dev up` proxy → none.
- No local dbt invocation, ever — the entire point is that warehouse
  credentials stay server-side.
- **Exit codes:** `0` — response `ok: true`; `1` — response `ok: false` (dbt
  reported errors); `2` — any error envelope (including
  `execution_timeout`), a transport failure, or no endpoint resolvable
  (reported on stderr).

## Scope boundary

Only these three paths execute dbt server-side. Full builds, runs, job
triggering, and any endpoint or CLI surface running arbitrary dbt commands
remain non-goals ([MVP-SCOPE.md §4](https://github.com/allentv/offtake/blob/main/MVP-SCOPE.md));
there is no request shape that smuggles a command through — bodies outside
the documented schema are rejected before execution.
