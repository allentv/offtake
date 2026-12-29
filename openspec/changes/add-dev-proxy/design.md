# Design

## Context

`webapi.py` is a stdlib `ThreadingHTTPServer` with a pure `route_request`
router and the uniform `{"error":{"code","message"}}` envelope; `add-login`
adds a guard that 401s every `/api/*` route except health and the
`/api/auth/*` routes (those exemptions are the seam this design slots
into). The CLI (`cli.py`) is entirely local today: argparse subcommands,
exit codes 0/1/2, no stack awareness. `add-rbac` (in flight) owns
identity→roles resolution the server will call per request. There is no
dbt version pin anywhere in the repo yet — the stack must start reporting
one. Motivation: proposal.md.

## Goals / Non-Goals

**Goals:**

- End-to-end proof-of-possession: the server trusts only signatures
  verified against a stored grant; the proxy adds transport, never trust.
- Zero claims material on disk: one keypair + one identity record locally.
- One endpoint-resolution helper every subcommand shares, precedence
  documented once.
- `doctor` and `dev login` are per-invocation; only `dev up` runs long.

**Non-Goals:** Stage-2 brokered compile/preview (add-develop-preview),
thin-client remote builds, any tunneling/relay beyond in-network
forwarding, a device-management UI beyond the approval page (list/revoke
are API-only for now), role logic (add-rbac), session handling
(add-login), offline/air-gap behavior.

## Decisions

**D1 — Registration flow: pre-auth pending request + browser approval +
poll, all under `/api/auth/*`.** `offtake dev login` generates the
keypair, then `POST /api/auth/device-requests` (exempt like the rest of
`/api/auth/*` by add-login's guard — no wording change needed there) with
`{device_id, public_key, label}` → `{request_id, approval_url}`. The CLI
opens `approval_url` (SPA route `/devices/approve`); the page — behind the
session guard — shows label + key fingerprint and requires an
authenticated identity to approve or deny, which creates the grant bound
to that session's subject. The CLI polls
`GET /api/auth/device-requests/{request_id}` (the unguessable
`request_id` gates only this registration's status, grants no data access,
expires on approval/deny/timeout). Revocation:
`DELETE /api/auth/devices/{device_id}` (session-authenticated; RBAC
capability decides who may revoke others' devices).
*Alternatives:* localhost callback — needs the stack to reach back into
the developer's machine (breaks in-network-only posture for remote
stacks); unauthenticated grant creation — anyone could register a key.

**D2 — Keys and signature: RSA/RS256 via PyJWT + `cryptography`.**
Keypair generated locally with `cryptography`; request signing is a compact
JWT whose claims are `{device_id, method, path, body_sha256, ts}` sent as
`X-Offtake-Device-Auth`, alongside `X-Offtake-Device-Id`. The server
verifies RS256 against the grant's stored public key, checks `ts` within a
±30 s window, and checks method/path/body match the claims (kills replay
with modification). CLI signs every stack-bound request itself, so the
signature is end-to-end — the proxy is never in the trust path; the proxy
may verify early with the locally stored public key but that is an
optimization, not a gate. *Alternatives:* Ed25519 — no stdlib support, no
smaller than what we already pull; symmetric HMAC shared secret — a secret
on both sides is exactly the claims-token shape this change rejects;
mTLS — rejected by the decided unix-socket transport. **Dependency note:**
this extends add-login's flagged PyJWT addition to its `[crypto]` extra
(`cryptography`); the `AGENTS.md` stdlib-first amendment is amended again
in this change, explicitly, never silently.

**D3 — Transport: stdlib HTTP over AF_UNIX, 0600 socket, no TCP listener.**
`dev up` serves plain HTTP on a unix socket at
`${OFFTAKE_DEV_STATE_DIR|~/.local/state/offtake/dev}/proxy.sock`
(directory 0700, socket 0600) using stdlib server classes with an
AF_UNIX socket; the client side reuses `http.client` against a unix
`sock`. The agent forwards to `--upstream` (env `OFFTAKE_UPSTREAM`,
default `http://localhost:8080` — Caddy's `/api/*` → ui-api), copying the
signed headers through unchanged. OS-user boundary is the whole
authorization story on this hop; that is why 0600 and no TCP.

**D4 — Endpoint resolution lives in one helper called from `main()`.**
`resolve_endpoint(flag_value)` implements flag > `OFFTAKE_ENDPOINT` >
"proxy socket live?" (non-blocking connect probe) > `None`. With `None`,
stack-backed code paths are simply skipped — subcommands behave exactly
as today (local-only, no error), preserving the CI contract. The resolved
endpoint is passed to subcommands that need the stack; the precedence and
`OFFTAKE_PROXY_SOCKET` (socket-path override) are documented in
`docs/dev-proxy.md`. *Alternative:* each subcommand resolves its own —
rejected, the precedence would drift per command.

**D5 — Grants: JSON file store, single writer.** Grants are records, not
sessions: `{device_id, public_key, subject, label, created_at, revoked}`
persisted in one JSON file under the stack's state dir (compose volume) so
a `ui-api` restart does not log every device out. Single-process server
matches add-login's precedent; writes are atomic (write-temp + rename).
The 401-on-revoked path needs no cache invalidation because D2 forces a
per-request lookup. Transport/store per contract policy: JSON on the wire
and at rest; no new encoding forms.

**D6 — Identity reference and role resolution are the server's job.**
The request carries `X-Offtake-Device-Id` + signature; `route_request`'s
guard resolves grant → subject → **roles fresh from the add-rbac seam on
every request** (no role caching, no role bytes through the proxy or CLI).
Role semantics, permission names, and enforcement points belong entirely
to add-rbac; this change only guarantees the resolution call site is
per-request. 401 (unknown/revoked device, bad signature) passes through
the proxy untouched; the CLI maps it to: re-login instruction on stderr,
exit 2, no retry.

**D7 — Version pin: `GET /api/version`, public like health, sourced from
`OFFTAKE_DBT_VERSION`.** Returns `{"dbt_version": "<x.y.z>" | null}`;
compose sets the env to the runner image's dbt version (single source of
truth checked at image build). It is deploy metadata like `/api/health`
and must be fetchable before any grant exists (doctor checks it even with
an invalid grant, reporting each failure separately), so it joins the
guard's public exemptions. **Coordination:** add-login's delta currently
says "health and the auth routes" — its owner must add the version route
to that exemption list (hand-off via Main; task tracked below). The spec
worded this as a 200-on-query contract deliberately so the seam is
explicit rather than incidental.

**D8 — `doctor` = list of pure checks, aggregate exit code.** Each check
returns `(name, ok, detail, category)`; doctor prints every failing check
in one run (no fail-fast) and exits: `0` all pass → `2` any
`category=config` failure → `1` only when a check's own execution failed
at runtime (e.g., version endpoint 500s while everything local is valid).
Checks: (1) `dbt --version --output json` parses → local version;
(2) local version == stack pin via resolved endpoint; (3)
`profiles.render()` with `OFFTAKE_CI_SCHEMA` set (reuses the existing
renderer); (4) `parse_job_spec` on `offtake.jobs.yml`; (5) device grant
present locally and accepted by the stack; (6) artifact store reachable
(`head_bucket` for s3://, directory writability for local roots — reuses
`artifacts` module). Unresolved endpoint → checks 2 and 5 report it as
config, exit 2. Exit codes reuse `cli.py`'s existing constants untouched.

## Risks / Trade-offs

- [add-login guard wording lags `/api/version`] → D7 coordination task;
  verify before merge; worst case the endpoint 401s and doctor reports two
  config failures — no security impact, only noise.
- [Device key theft by same-OS-user malware] → accepted: the decided
  threat model is the OS-user boundary (0600 socket + 0600 key). Server-side
  revocation (D5) is the kill switch; keys are never written elsewhere.
- [`cryptography` grows the dependency footprint] → extends the already
  flagged add-login amendment explicitly in proposal + tasks; smallest
  complete option for RSA keygen.
- [Signature freshness window races with a skewed clock] → ±30 s window is
  generous for one network; failure mode is a clean 401 → re-login message,
  never an authorization bypass.
- [Proxy-liveness probe races with agent startup] → transient; the CLI
  either routes through the socket it just reached or falls to the next
  precedence tier — never errors solely due to the probe.
- [Pending-request polling is unauthenticated] → `request_id` is
  unguessable, single-purpose, expiring, and reveals only approval status
  of that one registration; rate-limited server-side like add-login's
  login throttle.

## Migration Plan

Additive entirely: no proxy, no grant, no env → every command behaves as
today (endpoint resolution returns `None` and local-only paths run
unchanged). Compose gains `OFFTAKE_DBT_VERSION` (matching the runner
image's dbt) and `OFFTAKE_UPSTREAM` defaults; rollback = revert, grants
file is inert without the guard changes.

## Open Questions

None — grant-list UI, per-org device labels, and Stage-2 brokering are
scoped to their own changes, not deferred holes here.