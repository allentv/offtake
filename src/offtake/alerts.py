"""Alert channels for run outcomes (design D4, spec run-alerting).

Slack notifications are posted as JSON to ``OFFTAKE_SLACK_WEBHOOK_URL`` with
stdlib ``urllib`` (no provider packages). Email is deliberately out of this
module's send path — Airflow's native SMTP (``AIRFLOW__SMTP__*`` + task
``email`` flags) sends it from the DAG layer; this module only reports channel
configuration via :func:`channels_configured`.

Nothing here may mask a run outcome: unconfigured channels log one warning and
return, and send errors are caught and logged, never raised.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request

SLACK_WEBHOOK_ENV = "OFFTAKE_SLACK_WEBHOOK_URL"
SMTP_HOST_ENV = "AIRFLOW__SMTP__SMTP_HOST"
ALERT_EMAIL_ENV = "OFFTAKE_ALERT_EMAIL"

_LOG = logging.getLogger(__name__)

_REQUEST_TIMEOUT_SECONDS = 10


def channels_configured() -> bool:
    """True when a Slack webhook and/or an SMTP host is set."""
    return bool(os.environ.get(SLACK_WEBHOOK_ENV) or os.environ.get(SMTP_HOST_ENV))


def notify_failure(job: str, run_id: str, outcome: str, log_url: str | None = None) -> None:
    """Send a failure-level notification through the configured channels."""
    _notify("failure", job, run_id, outcome, log_url)


def notify_warning(job: str, run_id: str, message: str, log_url: str | None = None) -> None:
    """Send a warning-level notification through the configured channels."""
    _notify("warning", job, run_id, message, log_url)


def failure_callback(context) -> None:
    """Airflow ``on_failure_callback``: alert on the final attempt only.

    Proceeds only when ``ti.try_number == ti.max_tries + 1`` so retries don't
    alert-storm; context extraction is defensive — missing keys never raise.
    """
    ti = context.get("ti") or context.get("task_instance")
    if ti is None:
        return
    try_number = getattr(ti, "try_number", None)
    max_tries = getattr(ti, "max_tries", None)
    if try_number is None or max_tries is None or try_number != max_tries + 1:
        return
    task = context.get("task")
    dag_run = context.get("dag_run")
    job = (
        getattr(ti, "dag_id", None)
        or getattr(task, "dag_id", None)
        or getattr(dag_run, "dag_id", None)
        or "unknown"
    )
    run_id = getattr(ti, "run_id", None) or getattr(dag_run, "run_id", None) or "unknown"
    log_url = getattr(ti, "log_url", None)
    exception = context.get("exception")
    outcome = "failed" if exception is None else f"failed: {exception}"
    notify_failure(job, run_id, outcome, log_url)


def _notify(level: str, job: str, run_id: str, outcome: str, log_url: str | None) -> None:
    if not channels_configured():
        _LOG.warning(
            "alerting is unconfigured: set %s and/or %s; skipping %s notification for job %s run %s",
            SLACK_WEBHOOK_ENV,
            SMTP_HOST_ENV,
            level,
            job,
            run_id,
        )
        return
    webhook = os.environ.get(SLACK_WEBHOOK_ENV)
    if not webhook:
        # Email-only: Airflow's native SMTP sends it from the DAG layer.
        return
    text = f"[{level}] job {job} run {run_id}: {outcome}"
    if log_url:
        text = f"{text} — {log_url}"
    payload = {
        "text": text,
        "level": level,
        "job": job,
        "run_id": run_id,
        "outcome": outcome,
        "log_url": log_url,
    }
    try:
        _post_json(webhook, payload)
    except Exception as exc:  # noqa: BLE001 — delivery is best-effort, never raise into the run's outcome path
        _LOG.warning("slack notification failed for job %s run %s: %s", job, run_id, exc)


def _post_json(webhook: str, payload: dict) -> None:
    request = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
        response.read()
