# Proposal

## Why

`add-control-plane-observability` (sibling change, dependency — see below)
defines which control-plane signals are alert-worthy — failed dependency
readiness checks, `store_unavailable` 503s, approvals pending beyond an
operator-chosen age, audit write failures, develop timeouts
(`openspec/changes/add-control-plane-observability/specs/control-plane-observability/spec.md:158`
— "Alert-worthy signals are classified") — but deliberately leaves delivery
to the operator: its design records non-goal "alert *delivery* for these
signals … operator alerting is Prometheus/Alertmanager-side"
(`openspec/changes/add-control-plane-observability/design.md`, Non-Goals).
Yet this repo has no Prometheus, Alertmanager, or Grafana anywhere outside
`.venv/` (zero hits in `docs/`, `specs/`, `docker-compose.yml`), so as
shipped nothing ever delivers those signals. Meanwhile the transport for
delivering alerts already exists and is documented: the Slack-webhook/SMTP
channels whose "secrets never leave the server"
  (`docs/alerting.md:33-36`, `web/src/features/settings/notifications/NotificationsScreen.tsx:47-51`).
An operator today learns about a stalled approval queue or an audit store
outage only by watching logs.

## What Changes

- **Deliver the observability change's alert-worthy signals through the
  channels the repo already has.** The five alert-worthy signals are taken
  verbatim from `add-control-plane-observability`'s classification — this
  change does not invent, rename, or contradict that list — and are sent
  through the same Slack webhook / SMTP configuration that run alerting uses
  (`src/offtake/alerts.py:23-30`, env passthrough into the `ui-api` service
  at `docker-compose.yml:242-249`).
- **The control plane evaluates its own thresholds** with a small in-process
  evaluator (interval, sustained-failure window, burst threshold, one
  resolution message on recovery) — a flapping dependency never spams the
  channel. Alertmanager/Prometheus-based delivery is explicitly out of
  scope; the fork is argued in design.md, and the sibling
  `add-grafana-opentelemetry-integration` (batch sibling) owns the
  scrape/dashboard integration for operators who do run Prometheus.
- **Message contract**: signal name, level, observed value vs. threshold,
  first-failing time, and a pointer to `GET /api/health/ready` /
  `GET /api/metrics`; no secrets, no unbounded data.
- **Delivery is best-effort**: a send failure is logged as a warning and
  never affects control-plane requests or readiness — the same contract
  `docs/alerting.md:14-15` states for run alerts and
  `src/offtake/alerts.py:9-11` enforces ("send errors are caught and
  logged, never raised").
- **The Notification settings screen states what fires for control-plane
  alerts too** — a one-scenario amendment to the `run-alerting` capability,
  which already owns that screen's content contract
  (`openspec/specs/run-alerting/spec.md`, "Notification configuration is
  visible in the UI"). Channel configuration, test sends, and all run/freshness
  alerting behavior are unchanged.

## Capabilities

### New Capabilities

- `control-plane-alerting`: delivery of control-plane operational alerts —
  which signals deliver (consuming `control-plane-observability`'s
  classification), when delivery triggers (sustained window / burst /
  dedup / resolution), what a message contains, and failure behavior when a
  channel cannot take the message.

  Framing decision: separate from `run-alerting`, whose Purpose is notifying
  "when runs fail or freshness thresholds are violated"
  (`openspec/specs/run-alerting/spec.md` Purpose) — run events with job and
  run identifiers. Control-plane alerts have no job, run, or orchestrator
  involvement; they are process/dependency health. The two capabilities share
  channels and configuration but own different triggers and message shapes.

### Modified Capabilities

- `run-alerting`: one requirement only — "Notification configuration is
  visible in the UI" gains a scenario stating that the screen also says
  control-plane alerts notify through these channels. The requirement body
  and all three existing scenarios stay byte-identical. Nothing else in
  `run-alerting` changes: final-attempt failure alerts, freshness
  notifications, channel configuration, and test sends are untouched.

## Impact

- **Code**: a generic send path added to `src/offtake/alerts.py` (it
  owns channel detection and `_post_json`, `alerts.py:37-51,196-204`), a new
  evaluator module (daemon thread started next to
  `audit.start_retention_sweep()` at `src/offtake/webapi/server.py:37-44`,
  following the `audit.py:337-351` sweep pattern), and the WHAT_FIRES/banner
  copy in `web/src/features/settings/notifications/NotificationsScreen.tsx`.
- **API**: no new endpoints; no changes to `/api/health`,
  `/api/health/ready`, `/api/metrics`, `/api/alerts/channels`, or
  `/api/alerts/test`.
- **Dependencies**: none added (closed list in `AGENTS.md`, Conventions).
- **Depends on (sibling, this batch)**: `add-control-plane-observability`
  supplies the metric counters/gauges, the readiness cache, and the
  alert-worthy classification this change delivers. It must not be
  contradicted or duplicated; this change adds no metrics of its own.
- **Related sibling**: `add-grafana-opentelemetry-integration` (also being
  created in this batch) covers Prometheus/Grafana/OpenTelemetry
  integration; delivery via Alertmanager, if any operator wires it, belongs
  there — overlap is surfaced in design.md risks, not duplicated here.