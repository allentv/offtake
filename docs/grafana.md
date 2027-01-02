# Grafana dashboards and scrape setup

Offtake ships dashboards as versioned repo assets plus a complete
Prometheus scrape configuration, so an operator's existing Grafana gets
control-plane panels without editing JSON by hand. Everything lives under
`deploy/grafana/`:

```text
deploy/grafana/
  dashboards/                  # four dashboards, provisioned as files
    control-plane-overview.json  # readiness, requests, store unavailability
    approvals.json               # pending count, oldest pending age
    develop.json                 # slots in use, timeouts
    security-audit.json          # audit write failures, throttle trips
  provisioning/
    prometheus/prometheus.yml  # complete scrape job for GET /api/metrics
    grafana/datasources.yml    # Prometheus datasource (fixed uid)
    grafana/dashboards.yml     # file provider pointing at the dashboards
```

The metric families, their labels, and the alert-worthy classification are
defined in [observability.md](observability.md) — this page never restates
that table; when a metric changes there, the shipped dashboards are updated
in the same change (see [Stability contract](#stability-contract)).

## 1. Scrape the metrics endpoint

Copy `deploy/grafana/provisioning/prometheus/prometheus.yml` (or merge its
`scrape_configs` entry into your existing Prometheus config). The job is a
documented contract: job name `offtake-control-plane`, path
`/api/metrics`, 30s interval.

`/api/metrics` requires an admin machine-identity bearer token — issue one
and put it in the credentials file the job names:

```bash
docker compose exec -T ui-api offtake credentials issue \
  --name prometheus --scope artifacts:read --subject offtake
# prints otk_<id>_<secret> once; --subject must be an admin subject
```

```bash
echo 'otk_...' > /etc/prometheus/offtake_scrape_token   # mode 0600
```

Full auth rules (scopes, role resolution) are in
[observability.md](observability.md#authenticating-a-scrape).

## 2. Provision Grafana

Mount the provisioning directory and the dashboards next to Grafana
(compose fragment):

```yaml
  grafana:
    image: grafana/grafana:11.1.0
    volumes:
      - ./deploy/grafana/provisioning/grafana:/etc/grafana/provisioning:ro
      - ./deploy/grafana/dashboards:/var/lib/grafana/dashboards:ro
    ports:
      - "3000:3000"
```

`datasources.yml` creates the Prometheus datasource under the fixed uid
`offtake-prometheus` — every shipped panel queries exactly that uid;
`dashboards.yml` loads the four dashboards into the **Offtake** folder
with UI edits disabled (they are repo assets, not click-ops). Panels
populate as soon as the scrape in step 1 delivers series.

## Stability contract

The metric family names and label keys the shipped dashboards query are a
compatibility contract on the metrics endpoint:

- **Renaming, removing, or re-labeling a queried family or label key is a
  breaking change** that must update every dashboard in the same change.
- CI enforces it: a test extracts every metric identifier from the
  dashboard JSON and fails if any name is missing from the registry, if
  any family has no panel, or if a queried label key doesn't exist
  (`tests/test_grafana_dashboards.py`).
- This change adds, renames, and re-labels **nothing** — dashboards follow
  the registry, never the other way around.

## Alert-worthy panel mapping

Panels backed by the five alert-worthy families (the classification in
[observability.md](observability.md#alert-worthy-signals)) carry a red
threshold marked "alert-worthy" in the panel title; informational panels
(request counts, develop in-flight usage, login throttle trips, pending
count) are deliberately unmarked:

| Dashboard | Marked panels | Signal |
|---|---|---|
| Control plane overview | Readiness dependency checks | `readiness` |
| Control plane overview | Store unavailable responses | `store_unavailable` |
| Approvals | Oldest pending approval age | `approval_age` |
| Develop | Develop timeouts | `develop_timeouts` |
| Audit & security | Audit write failures | `audit_write_failures` |

Threshold values shown on the panels are **examples** that visualize the
classification — the operative thresholds and trigger windows are
`OFFTAKE_ALERT_*` in [alerting.md](alerting.md#control-plane-alerts).

## Alert routing: replace, never complement

Built-in control-plane delivery already pages on those five signals
([alerting.md](alerting.md#control-plane-alerts)). If you route a signal
through Alertmanager or Grafana-side alerting instead, **disable built-in
delivery** (`OFFTAKE_ALERTS_ENABLED=false`) so the signal notifies exactly
once — two paths for the same condition double-pages you, and that is the
one configuration this repository explicitly warns against. The
classification itself stays single-sourced in observability.md; routing
guidance *replaces* built-in delivery for a signal, it never complements
it.

## Verifying

1. `promtool check config <your prometheus.yml>` — validates the job.
2. Prometheus → Status → Targets: `offtake-control-plane` UP.
3. Grafana → Dashboards → **Offtake** folder: four dashboards, panels
   populating within one scrape interval.

The repo's own gate for these assets:
`uv run pytest tests/test_grafana_dashboards.py tests/test_grafana_provisioning.py`.
