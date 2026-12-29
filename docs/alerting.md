# Alerting

How Offtake tells you a run failed — and what happens when no channel is
configured. Environment variables and defaults: [install.md](install.md#environment-variables).

## What fires

- Every DAG task carries a failure callback (`offtake.alerts`), and it fires
  only on the task's **final attempt** — retries never alert-storm. The retry
  count comes from `OFFTAKE_JOB_RETRIES` (default `1`).
- A failed run alerts, including failures caused by dbt data tests: `dbt
  build` exits non-zero, the task fails, the callback runs.
- Successful runs stay silent — no failure notification.
- A send error (unreachable webhook, SMTP hiccup) is logged as a warning and
  never changes the run's outcome.

## Channels

| Channel | Configuration |
|---|---|
| Slack | `OFFTAKE_SLACK_WEBHOOK_URL` — JSON payload with job name, run id, outcome, and log link |
| Email | Airflow's native SMTP: `AIRFLOW__SMTP__SMTP_HOST`, `AIRFLOW__SMTP__SMTP_PORT`, `AIRFLOW__SMTP__SMTP_USER`, `AIRFLOW__SMTP__SMTP_PASSWORD`, `AIRFLOW__SMTP__SMTP_MAIL_FROM`, with `OFFTAKE_ALERT_EMAIL` as the recipient address |

Both channels can be configured at once; each configured channel gets the
notification. A configured SMTP host counts as a configured channel even
without a Slack webhook.

## When no channel is configured

Runs proceed normally and the run outcome is recorded as usual. The system
logs exactly one warning per failed notification and returns without raising:

```
alerting is unconfigured: set OFFTAKE_SLACK_WEBHOOK_URL and/or
AIRFLOW__SMTP__SMTP_HOST; skipping <level> notification for job <job> run <run>
```

## Freshness notifications

A job that opts in with `freshness: true` ([job-spec.md](job-spec.md)) runs
`dbt freshness` after a successful build and reports through these same
channels:

- **warn-level** breach → a warning-level notification; the run is *not*
  marked failed.
- **error-level** breach → the freshness task fails (dbt exits non-zero), so
  the final-attempt failure alert fires.
