"""Alert channels for run outcomes (design D4, spec run-alerting).

Slack notifications are posted as JSON to ``OFFTAKE_SLACK_WEBHOOK_URL`` with
stdlib ``urllib`` (no provider packages). Email is deliberately out of this
module's send path — Airflow's native SMTP (``AIRFLOW__SMTP__*`` + task
``email`` flags) sends it from the DAG layer; this module only reports channel
configuration via :func:`configured_channels` and delivers the operator's
one-shot test send via :func:`send_test`.

Nothing here may mask a run outcome: unconfigured channels log one warning and
return, and send errors are caught and logged, never raised.
"""

from __future__ import annotations

import json
import logging
import os
import smtplib
import urllib.request
from collections.abc import Mapping
from email.message import EmailMessage

SLACK_WEBHOOK_ENV = "OFFTAKE_SLACK_WEBHOOK_URL"
SMTP_HOST_ENV = "AIRFLOW__SMTP__SMTP_HOST"
ALERT_EMAIL_ENV = "OFFTAKE_ALERT_EMAIL"
SMTP_PORT_ENV = "AIRFLOW__SMTP__SMTP_PORT"
SMTP_USER_ENV = "AIRFLOW__SMTP__SMTP_USER"
SMTP_PASSWORD_ENV = "AIRFLOW__SMTP__SMTP_PASSWORD"
SMTP_MAIL_FROM_ENV = "AIRFLOW__SMTP__SMTP_MAIL_FROM"
SMTP_STARTTLS_ENV = "AIRFLOW__SMTP__SMTP_STARTTLS"

_LOG = logging.getLogger(__name__)

_REQUEST_TIMEOUT_SECONDS = 10


def configured_channels() -> dict[str, bool]:
    """Which channels are configured — the single source of truth (design D1).

    Presence booleans only; callers never see a value behind them, so this
    feeds both the firing path and ``GET /api/alerts/channels`` without
    drifting. A configured SMTP host counts even without a recipient
    (docs/alerting.md).
    """
    return {
        "slack": bool(os.environ.get(SLACK_WEBHOOK_ENV)),
        "email": bool(os.environ.get(SMTP_HOST_ENV)),
    }


def channels_configured() -> bool:
    """True when at least one channel is configured."""
    return any(configured_channels().values())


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


def send_test() -> dict[str, dict[str, object]]:
    """Deliver a test message through every configured channel (design D2).

    Synchronous; each configured channel lands in exactly one of ``sent`` /
    ``failed``. A rejecting channel is reported, never swallowed — that
    feedback is the feature (design D4). Callers gate on
    :func:`channels_configured` first; this function itself sends nothing
    when no channel is configured.
    """
    sent: dict[str, object] = {}
    failed: dict[str, object] = {}
    channels = configured_channels()
    if channels["slack"]:
        try:
            _post_json(os.environ.get(SLACK_WEBHOOK_ENV) or "", _test_payload("slack"))
            sent["slack"] = True
        except Exception as exc:  # noqa: BLE001 — delivery failure must surface in the response
            failed["slack"] = str(exc) or type(exc).__name__
    if channels["email"]:
        try:
            _send_test_email()
            sent["email"] = True
        except Exception as exc:  # noqa: BLE001 — delivery failure must surface in the response
            failed["email"] = str(exc) or type(exc).__name__
    return {"sent": sent, "failed": failed}


def _test_payload(channel: str) -> dict:
    return {
        "text": f"Offtake test notification: the {channel} channel is wired up.",
        "level": "test",
        "channel": channel,
    }


def _send_test_email() -> None:
    """Direct SMTP test send through Airflow's ``AIRFLOW__SMTP__*`` settings.

    The run path stays on Airflow's native email (module docstring); this
    direct send exists only so :func:`send_test` can prove the channel
    before an incident (design D2).
    """
    _send_email(
        "Offtake test notification",
        "This is a test notification from Offtake. "
        "If you are reading it, the email channel works.",
    )


def _send_email(subject: str, body: str) -> None:
    """Direct SMTP send through Airflow's ``AIRFLOW__SMTP__*`` settings.

    Shared by the test send and control-plane signal delivery
    (add-control-plane-alert-delivery D2) — neither has a run/DAG to hang an
    email on. Missing recipient, bad port, refused connection, or a rejected
    message all raise for the caller to report.
    """
    host = os.environ.get(SMTP_HOST_ENV) or ""
    port = int(os.environ.get(SMTP_PORT_ENV) or 587)
    recipients = [
        addr.strip() for addr in (os.environ.get(ALERT_EMAIL_ENV) or "").split(",") if addr.strip()
    ]
    if not recipients:
        raise ValueError(f"no recipient: set {ALERT_EMAIL_ENV}")
    user = os.environ.get(SMTP_USER_ENV) or ""
    sender = os.environ.get(SMTP_MAIL_FROM_ENV) or user or recipients[0]
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(body)
    starttls = (os.environ.get(SMTP_STARTTLS_ENV) or "true").lower() != "false"
    with smtplib.SMTP(host, port, timeout=_REQUEST_TIMEOUT_SECONDS) as client:
        if starttls:
            client.starttls()
        if user:
            client.login(user, os.environ.get(SMTP_PASSWORD_ENV) or "")
        client.send_message(message)


def notify_signal(level: str, signal: str, text: str, detail: Mapping[str, object]) -> bool:
    """Deliver a control-plane signal message (add-control-plane-alert-delivery D2/D5).

    Shares :func:`configured_channels` with the run path so "configured"
    never drifts; email goes over the direct SMTP path because no run exists
    to hang the message on. ``detail`` supplies the bounded evidence fields
    — only the fixed contract keys (``observed``, ``threshold``, ``since``,
    ``endpoints``, ``resolved``) are copied into the payload, so neither
    unbounded data nor env values can ride along.

    Returns ``True`` when at least one configured channel accepted the
    message (re-sending would duplicate the channels that succeeded),
    ``False`` when none did. Never raises: every failure is a warning.
    """
    channels = configured_channels()
    if not (channels["slack"] or channels["email"]):
        return False
    payload = {
        "text": text,
        "level": level,
        "signal": signal,
        "observed": detail.get("observed"),
        "threshold": detail.get("threshold"),
        "since": detail.get("since"),
        "endpoints": detail.get("endpoints"),
        "resolved": bool(detail.get("resolved")),
    }
    delivered = False
    if channels["slack"]:
        try:
            _post_json(os.environ.get(SLACK_WEBHOOK_ENV) or "", payload)
            delivered = True
        except Exception as exc:  # noqa: BLE001 — delivery is best-effort, never raise into the control plane
            _LOG.warning("slack signal notification failed for %s: %s", signal, exc)
    if channels["email"]:
        try:
            _send_email(f"Offtake control-plane [{level}] {signal}", _signal_body(text, payload))
            delivered = True
        except Exception as exc:  # noqa: BLE001 — delivery is best-effort, never raise into the control plane
            _LOG.warning("email signal notification failed for %s: %s", signal, exc)
    return delivered


def _signal_body(text: str, payload: dict) -> str:
    """Email body: the human line, then the same bounded fields as Slack (D5)."""
    evidence = "\n".join(f"{key}: {value}" for key, value in payload.items() if key != "text")
    return f"{text}\n\n{evidence}"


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
