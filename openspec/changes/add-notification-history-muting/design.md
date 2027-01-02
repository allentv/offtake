# Design

## Context

- All run notifications funnel through one fire point: `src/offtake/alerts.py` —
  `configured_channels()` is the single source of truth for channel presence
  (design D1 of the archived notification-settings change), `_notify()`
  (`src/offtake/alerts.py:164`) does the send-and-log-never-raise, and
  `failure_callback()` (`src/offtake/alerts.py:91`, final attempt only) plus the
  freshness warning call (`src/offtake/orchestrators/airflow_tasks.py:58`) are
  the only callers.
- Sends execute in **two processes**: the Airflow worker (failure callback,
  freshness warning) and the `ui-api` service (test sends,
  `src/offtake/webapi/admin_routes.py:102-119`). Any shared state must be
  reachable from both.
- `$OFFTAKE_ARTIFACTS_ROOT` is exactly that shared, restart-safe root:
  dual-backend (`src/offtake/artifacts.py:10,26`), set on every compose
  service, with `write_event`/`read_event`/`list_objects` already implemented
  (`src/offtake/artifacts.py:305,326,218`) and proven by CI events and run
  snapshots. The `add-durable-control-plane-state` sibling establishes the
  key convention `<root>/control-plane/<name>` for operational state.
- The UI already exists: `/settings/notifications` is registered
  (`web/src/app/router.tsx:14,71`) and the screen shows channel presence,
  an unconfigured banner, the "what fires" contract, and test sends
  (`web/src/features/settings/notifications/NotificationsScreen.tsx`).
  `GET /api/jobs` (`src/offtake/webapi/read_routes.py:28`) can enumerate jobs
  for a routing table.
- The recorded gap: `openspec/changes/archive/2026-12-30-add-notification-settings/design.md:25`.
- The ratified guarantees stay untouched: this change adds requirements to
  `run-alerting` only; the existing five requirements and their scenarios are
  byte-identical (pure ADDED delta).

## Goals / Non-Goals

**Goals:**

- An operator can route, mute, and audit run notifications without touching
  env vars, restarting services, or grepping logs.
- Every notification attempt leaves a durable trace — including ones muting
  suppresses — answerable from the same screen that configures channels.
- A mute is impossible to forget: bounded, visible, and inert after expiry
  even if nobody sweeps it.

**Non-Goals:**

- Control-plane signals (audit, HA, backup, deployment events) — the sibling
  change `add-control-plane-alert-delivery` owns those; this change covers
  only run-originated notifications (failures, freshness, tests).
- New channel *destinations* (extra Slack webhooks, per-team recipients).
  Channels stay deploy-time env vars — the archived change's D2/D3 decision
  stands; routing selects among channels that are already configured.
- Editing channel env config from the UI, notification *content* templates,
  escalation policies, digest/batching, and alerting on scheduler-level
  events (missed schedules).
- Auth posture changes: undeclared alert routes remain admin-gated by the
  existing guard, same as `GET /api/alerts/channels` today.

## Decisions

### D1 — Routing resolution: override ⊕ default, intersected with configured

At fire time, `_notify()` resolves effective channels as:
`(job override ?? all configured channels) ∩ configured channels`. The
override is a channel *set* (`slack`, `email`, or both) — never a URL or
address, so no secret ever enters routing state and `configured_channels()`
stays the only channel-presence truth. An override naming only unconfigured
channels collapses to the empty set and reuses the existing "alerting is
unconfigured" warning path (`docs/alerting.md` "When no channel is
configured"), which is exactly what the spec scenario pins.

**Alternative — per-job destination (own webhook/recipient):** rejected:
it requires secret-bearing config per job (job YAML or new named env vars),
expanding the secret surface the notification-settings change deliberately
avoided (its D3: presence booleans only). If an operator later needs a
second Slack workspace, add *named* env channels first, then let overrides
select them — the resolution rule above does not change.

**Where configured — the existing Notification settings screen**, not the job
YAML: routing is paging policy, an operator action made when an incident is
noisy, and must also work for jobs the operator did not author; job-spec
edits (`docs/job-spec.md`) require project write access and a re-import, and
would split channel state (screen) from routing state (YAML). The screen
lists jobs from `GET /api/jobs` and PUTs overrides to
`GET/PUT /api/alerts/routing`.

### D2 — History store: one JSON record per (attempt, channel) under the artifact store root

Records live at `<root>/control-plane/notifications/<day>/<id>.json`,
written with the `write_event` pattern (atomic temp-file replace locally,
single `put_object` on `s3://`) and listed with `list_objects`. One record
per attempt *per channel* makes the spec's filter-by-channel query and
per-channel outcome trivial; test sends record the same shape with a `test`
origin. Retention mirrors audit's age-based sweep
(`openspec/specs/audit/spec.md:289`): `OFFTAKE_ALERT_HISTORY_RETENTION_DAYS`
default 30, sweep deletes records older than the window.

**Alternative — SQLite like today's audit:** rejected: alert sends happen in
the Airflow worker and `ui-api` in different containers — a local file is
neither shared nor restart-safe, and the Helm chart's zero-PVC rule
(`config-guard.yaml` rejects filesystem roots, per `add-durable-control-plane-state`)
forbids adding one. **Alternative — keep history only in logs:** rejected:
logs are rebuildable scratch (they are explicitly *not* a source of truth in
`add-durable-control-plane-state` D7) and cannot answer "did this run page
last night?" after rotation.

Routing and mute state use the same root, keys
`control-plane/alert-routing.json` (per-job map) and
`control-plane/alert-mutes.json` (list of mutes), per the sibling's D1
convention — both are small, low-churn documents read once per
notification.

### D3 — Alerting fails open; history is best-effort and mute lookups never silence by accident

Order of operations in `_notify()`: read routing + mute state → resolve
channels → record/attempt → transmit → record outcomes.

- History write failure → log a warning, deliver anyway. Alerting is the
  safety property; a store outage must not swallow a page (the existing
  spec already makes send failures log-and-continue).
- Routing/mute read failure → fall back to default channels and no mute
  (fail open), log a warning. **Trade-off accepted:** during a store outage
  a declared mute may page. Paging during an outage beats silent misses;
  muting is a convenience, the failed-run guarantee is a contract.

**Alternative — fail closed on mute read (suppress when state
unreachable):** rejected: it converts a storage blip into exactly the
"silently missed page" the ratified requirement exists to prevent.

### D4 — Mute model: mandatory expiry, hard cap, evaluated at send time

A mute is `{id, scope: global|job, job?, created_at, created_by,
expires_at}` stored in `control-plane/alert-mutes.json`. The API rejects a
mute without `expires_at` or beyond the cap (`OFFTAKE_MUTE_MAX_DAYS`,
default 7) with the standard error envelope. Correctness never depends on a
sweeper: `_notify()` compares `now < expires_at` at fire time, so an expired
mute is inert even if nothing ever deletes it; the UI offers presets (1 h /
4 h / 24 h / 7 d) plus a countdown and an "end now" delete. Runs are never
consulted for mute state — the scheduler and DAGs run exactly as before.

**Alternative — indefinite mute until manually removed:** rejected — it is
the "silently permanent" failure the requirement forbids. **Alternative —
sweeper-driven expiry:** rejected as the *mechanism* (a missed sweep would
extend a mute); sweeps may tidy storage but expiry is evaluated per send.

### D5 — History endpoint + sections on the existing settings screen (not a new route)

`GET /api/alerts/history?job=&run_id=&channel=&level=&outcome=&limit=&cursor=`
alongside the existing alert routes (`src/offtake/webapi/admin_routes.py:102`),
same envelope/guard posture. The screen gains three sections — routing table,
mute controls, recent history (DataTable + EmptyState + ErrorNotice, the
pattern every screen already uses, e.g. `web/src/features/jobs/JobDetail.tsx`).

**Alternative — endpoint only (no UI):** rejected: mutes an operator cannot
see or bound are exactly how a mute becomes permanent, and the screen's
stated job is "is my paging wired up?" (`docs/alerting.md`) — history is the
second half of that question. **Alternative — a separate /alerts/history
route:** rejected as churn: it needs a nav entry (nav registration is its own
concern, `add-settings-nav`), splits the diagnostic context from the config
it explains, and at a 30-day retention window a filtered in-page list is
plenty. Revisit a dedicated route only if history outgrows the section.

### D6 — Test sends bypass mutes and always record

`POST /api/alerts/test` (`admin_routes.py:109`) reports per-channel outcomes
as its core contract (`run-alerting`: "Operators can send a test
notification"); muting it would hide the very feedback it exists for. Test
sends skip the mute check but record history like any other attempt.

## Risks / Trade-offs

- [Store round trip in the failure callback adds latency before a page] →
  one document GET (routing/mutes are small); the callback already does
  network I/O (webhook/SMTP), and failures are low-volume. If measurement
  ever objects, a short-TTL in-process cache is the escalation — not added
  speculatively (same stance as `add-durable-control-plane-state` D6).
- [`add-control-plane-alert-delivery` (sibling) may also want a delivery
  history] → reconciled: this change owns run-originated notifications and
  test sends and defines the history *record shape* (the proposal's
  boundary, now pinned in the delta's opening sentence). Control-plane
  alert sends are deliberately not recorded here — that change logs its
  own send failures as warnings and tracks FIRED/recovery in its own
  evaluator state. Reusing this record shape later would be a future
  extension of this change's contract, not an overlap left open.
- [`add-durable-control-plane-state` owns the `control-plane/` prefix] →
  keys follow its D1 convention; if its layout shifts during this batch, the
  key constants are the only touch point.
- [History carries run metadata at volume] → one small JSON object per
  channel per attempt, age-bounded by retention; records store reasons and
  outcomes only — never payloads, webhook URLs, or credentials (screen rule
  extends the existing "no secrets" contract).
- [Concurrent callbacks writing state documents] → `write_event` is an
  atomic replace / single put, record ids are unique (timestamp + random
  suffix), and mute/routing writes are admin-initiated low-frequency PUTs;
  no read-modify-write ordering matters across processes.

## Migration Plan

1. Deploy: purely additive — new store keys, new endpoints, new screen
   sections; no env var, schema, or contract changes. Absent keys behave as
   "no overrides, no mutes, empty history", i.e., today's behavior.
2. `docs/alerting.md` gains routing/mute/history sections; retention and
   mute-cap env vars documented with defaults.
3. Rollback = revert the commit; orphaned store keys are inert under the old
   code.

## Open Questions

None — the store, screen-vs-endpoint, routing model, and mute expiry
semantics are all decided above.