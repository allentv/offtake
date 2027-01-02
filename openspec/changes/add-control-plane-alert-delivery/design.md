# Design

## Context

Motivation and evidence live in proposal.md — Why. The constraints that
shape this design:

- The sibling change `add-control-plane-observability` (dependency) ships
  `GET /api/health/ready` and `GET /api/metrics`, stores readiness results
  from the last evaluation (its D5), keeps counters/gauges in a stdlib
  registry under a `threading.Lock` (its D3), and classifies five signals
  as alert-worthy in `# HELP` text (its D6; spec requirement "Alert-worthy
  signals are classified"). Its design explicitly defers delivery
  ("operator alerting is Prometheus/Alertmanager-side") — but the repo ships
  no Prometheus, Alertmanager, or Grafana anywhere outside `.venv/` (zero
  hits across `docs/`, `openspec/specs/`, `docker-compose.yml`).
- The delivery transport already exists: `src/offtake/alerts.py` owns
  channel detection (`configured_channels`, `alerts.py:37-51`), the Slack
  POST (`_post_json`, `alerts.py:196-204`, 10 s timeout at
  `alerts.py:34`), a direct SMTP send used by the test send
  (`_send_test_email`, `alerts.py:129-161`), and the never-raise contract
  (`alerts.py:9-11`). The `ui-api` service (the control-plane API,
  `docker-compose.yml:168-174`) already receives the channel env vars
  (`docker-compose.yml:242-249`), and the Notification settings screen
  (`web/src/features/settings/notifications/`, route at
  `web/src/app/router.tsx:14,71`) proves the channels work before an
  incident.
- `_notify`'s message shape is run-shaped (`job`/`run_id`/`outcome`,
  `alerts.py:179-189`) and its email path short-circuits to Airflow's DAG
  layer (`alerts.py:175-178`) — control-plane signals have no job, run, or
  DAG.
- Repo constraints: closed runtime-dependency list (`AGENTS.md`,
  Conventions), 500-line file budget (`tests/test_file_lengths.py`), and
  an existing daemon-thread pattern — the audit retention sweep
  (`src/offtake/audit.py:337-351`) started at server startup
  (`src/offtake/webapi/server.py:37-44`).

See proposal.md for motivation; this document resolves how.

## Goals / Non-Goals

**Goals:**

- Deliver exactly the five alert-worthy signals from the sibling's
  classification, through the channels run alerting already uses.
- Bounded, deduplicated delivery: sustained-failure window, burst
  threshold, one resolution message on re-arm.
- A message contract (signal, level, value vs. threshold, onset, where to
  look) with no secrets and no unbounded data.
- Delivery that is strictly best-effort: nothing a channel does can affect
  the control plane.

**Non-Goals:**

- Prometheus/Alertmanager/Grafana-based delivery (fork argued in D1; the
  sibling `add-grafana-opentelemetry-integration` owns scrape/dashboards).
- Repeating reminders while a fired condition persists — one alert, then
  silence until recovery or re-arm.
- Per-signal routing, muting, and delivery history — owned by the batch
  sibling `add-notification-history-muting`, which explicitly scopes itself
  to run-originated notifications (its proposal, Sibling boundary).
- New metrics or a new classification — both are
  `control-plane-observability`'s contract; this change adds neither.

## Decisions

**D1: The control plane evaluates its own thresholds; Alertmanager-based
delivery is out of scope.** The fork: (a) ship Prometheus alert rules +
Alertmanager wiring; (b) evaluate signals in-process and send through the
existing channels; (c) evaluate lazily on readiness/metrics requests.
Chosen: (b). Arguments from what the code supports: nothing in the repo
speaks Prometheus — no scrape config, no alert rules, no Alertmanager
service in `docker-compose.yml` (7 services, no monitoring stack) — so (a)
would deliver nothing on a default install and would need a flagged
amendment to the closed dependency list (`AGENTS.md`, Conventions) for
components this change does not build; the sibling's exposition endpoint is
pull-based and only exists while someone scrapes it, making (c) silent on
an idle system exactly when approval-age alerts matter. The transport for
(b) is already wired end-to-end (env passthrough
`docker-compose.yml:242-249`, channels/test endpoints
`src/offtake/webapi/admin_routes.py:102-119`). The sibling's design
recorded delivery as operator-side Prometheus/Alertmanager; its *spec* is
silent on delivery (it only classifies), so building delivery in-process
supersedes that design-side assumption without contradicting the sibling
spec. Operators who do run Prometheus get Alertmanager/Grafana-side alert
routing from the batch sibling `add-grafana-opentelemetry-integration`,
which owns the scrape job and dashboards — see Risks for the overlap.

**D2: Extend the `alerts.py` channel layer with a generic send; put
evaluation in a new module.** `alerts.py` is the single source of truth for
channel configuration (`alerts.py:37-44`) and owns the transport helpers;
a control-plane send (`notify_signal(level, signal, text, detail)`) joins it
so `configured_channels()` never drifts. Email for these messages uses the
existing direct-SMTP path (`_send_test_email`'s mechanism —
`alerts.py:129-161`) because there is no DAG to hang a run email on. The
evaluator — interval loop, per-signal state machine, env thresholds — lives
in a new `src/offtake/control_plane_alerts.py` (well under the 500-line
budget), keeping `alerts.py` close to the run-alerting shape its docstring
pins (`alerts.py:1-12`). Alternative: a standalone notification module with
its own channel reading — rejected: two sources of truth for what
"configured" means, exactly what `configured_channels`' docstring forbids.

**D3: Trigger semantics — per-signal state machine
`OK → PENDING → FIRED → (recover) OK`.** One evaluator loop every
`OFFTAKE_ALERT_INTERVAL_SECONDS` (default 60):
- Gauge/readiness signals (per-dependency readiness, approval age): a
  failing evaluation increments `PENDING`; on the Nth consecutive failure
  (`OFFTAKE_ALERT_SUSTAINED_EVALS`, default 3) → send alert → `FIRED`.
- Counter signals (`store_unavailable`, audit write failures, develop
  timeouts): failure = counter delta since the last evaluation; a delta ≥
  `OFFTAKE_ALERT_BURST_COUNT` (default 5) in one interval fires
  immediately, otherwise the consecutive-interval rule applies.
- `FIRED` is silent while the condition persists (dedup). A recovery
  evaluation sends one resolution message and returns to `OK` (re-arm).
  A condition that recovers while `PENDING` resets to `OK` silently — that
  is the anti-flap window.
- Approval age uses `OFFTAKE_ALERT_APPROVAL_AGE_SECONDS` — the
  "operator-chosen age threshold" the sibling's classification requires.
- Delivery failure: a send that raises leaves the signal in `PENDING`/
  unsent, so the next evaluation retries; `FIRED` is entered only after a
  successful send, which makes "no duplicates once delivered" structural.

**D4: Levels — failure for control-plane impairment, warning for attention
signals.** Failed dependency readiness checks, `store_unavailable` bursts,
and audit write failures are `failure` (the control plane cannot serve
normally); approval-age breaches and develop timeouts are `warning`
(operational attention, plane healthy). Alternative: everything failure —
rejected: trains operators to ignore the page. The vocabulary matches the
existing levels (`failure`/`warning` at `alerts.py:58,63` and the
warn/error levels in `docs/alerting.md`, Freshness notifications).

**D5: Message contract.** Slack payload mirrors the existing shape
(`alerts.py:179-189`): a human `text` line plus bounded fields — `level`,
`signal` (one of the fixed five names), `observed`, `threshold`,
`since` (first failing evaluation) — and email carries the same content as
plain text. Every message ends with a pointer to `GET /api/health/ready`
and `GET /api/metrics` (admin-authed per the sibling's D4) so the operator
jumps from page to evidence. Resolution messages reuse the same fields with
`resolved: true`. Bounded-field discipline mirrors the sibling's
bounded-labels rule; secrets can never appear because the payload only
carries evaluator state, never env values.

**D6: Evaluator lifecycle — daemon thread at startup, like the audit
sweep.** Started idempotently in `main()`
(`src/offtake/webapi/server.py:37-44`, next to
`audit.start_retention_sweep()` at `:43`) with the audit sweep's
per-process idempotence pattern (`audit.py:340-345`); it reads sibling
state in-process (counters, gauges, readiness cache from
`control-plane-observability`'s `metrics` module) rather than scraping the
own HTTP endpoint — no auth round-trip, no self-load, works before/without
any external scraper. It never runs in a request path. When no channel is
configured it evaluates but does not send, logging the unconfigured warning
once per firing transition (mirroring `docs/alerting.md`'s "exactly one
warning" discipline) instead of once per interval.

**D7: No API surface; one line of UI copy.** No new endpoints — channels
(`GET /api/alerts/channels`) and test sends (`POST /api/alerts/test`)
already exist and stay as-is. The Notification settings screen's WHAT_FIRES
list (`NotificationsScreen.tsx:28-31`) gains a line stating control-plane
health alerts notify through these channels, and the unconfigured banner
(`NotificationsScreen.tsx:88-89`) mentions control-plane silence — the
`run-alerting` spec delta covers both scenarios under the requirement that
already owns this screen.

## Risks / Trade-offs

- [**Overlap with `add-grafana-opentelemetry-integration` (batch
  sibling)**] → That change ships a documented Prometheus scrape job and
  dashboards; an operator who also routes Alertmanager alerts off the same
  `/api/metrics` series could notify twice for one condition. Built-in
  delivery is the default path that works with zero extra infrastructure;
  the grafana sibling owns scrape/dashboards and does not claim delivery.
  Mitigation (reconciled): the grafana sibling now pins the *replace, not
  complement* rule in its own artifacts — design D7, the docs-requirement
  scenario "Routing guidance prevents double-notify", and its
  `docs/grafana.md` task — so applying either change ships the
  de-duplication guidance without a deferred follow-up.
- [**Dependency on `add-control-plane-observability`**] → The evaluator
  reads that change's metric names, gauges, and readiness cache; if its
  implementation diverges from its spec, delivery breaks with it. Stated
  explicitly in proposal.md; this change adds no metrics of its own and
  contradicts none of its scenarios.
- [**Sibling design assumed operator-side delivery**] →
  `add-control-plane-observability/design.md` Non-Goals call operator
  alerting "Prometheus/Alertmanager-side". D1 supersedes that assumption;
  no spec conflict exists (its spec only classifies). The sibling's design
  text belongs to that change — flagged here rather than edited there.
- [**Multiple control-plane replicas double-send**] → If
  `add-ha-control-plane` runs replicas, each runs an evaluator and pages
  once per replica. Defer: a single-elected evaluator or an env kill-switch
  (`OFFTAKE_ALERTS_ENABLED`, default on) is enough for now; coordinate with
  the HA change at apply time.
- [**Overlap with `add-notification-history-muting`**] → Reconciled: its
  history records run-originated and test notifications only (its delta's
  opening sentence now says so); control-plane alert sends stay out — send
  failures are logged as warnings per this change's own requirement, and
  FIRED/recovery state lives in its evaluator. Reusing the record shape
  later is muting's contract to extend, not an open overlap. Muting
  control-plane alerts is out of scope in both changes.
- [No repeating reminders while FIRED] → A long outage pages once and goes
  quiet until recovery. Accepted: repeats without a retention concept
  re-create the spam the window exists to prevent; history (sibling) will
  show the send.
- [Evaluator thread in tests] → Follows the audit-sweep seam pattern
  (start/stop idempotent, no network in tests — send seams monkeypatched
  like `alerts.py` tests do).

## Migration Plan

Purely additive. Default install: channel env vars empty
(`docker-compose.yml:242-249` defaults) → evaluator silent except the
one-time unconfigured warning per firing. Operators who already configure
channels for run alerts automatically receive control-plane alerts —
intended, and the documented opt-out is leaving channels unconfigured plus
the `OFFTAKE_ALERTS_ENABLED` switch. Deploy = normal release; rollback =
revert.

## Open Questions

None — thresholds/interval are env-tunable with defaults (D3), the
Alertmanager fork is resolved (D1), and replica coordination is recorded as
a risk against `add-ha-control-plane` rather than blocking this change.
