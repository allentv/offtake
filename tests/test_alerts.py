import json
import logging
import urllib.request
from types import SimpleNamespace

import pytest

from offtake import alerts


class _FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return b"ok"


def _install_opener(monkeypatch, error=None):
    """Record every webhook POST; optionally raise on send."""
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        if error is not None:
            raise error
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


def _payload(request):
    return json.loads(request.data)


@pytest.fixture
def no_channels(monkeypatch):
    monkeypatch.delenv(alerts.SLACK_WEBHOOK_ENV, raising=False)
    monkeypatch.delenv(alerts.SMTP_HOST_ENV, raising=False)
    monkeypatch.delenv(alerts.ALERT_EMAIL_ENV, raising=False)


@pytest.fixture
def slack(no_channels, monkeypatch):
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, "https://hooks.slack.test/services/T0/B0/XYZ")
    return "https://hooks.slack.test/services/T0/B0/XYZ"


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- channels_configured ---------------------------------------------------


def test_channels_configured_none(no_channels):
    assert alerts.channels_configured() is False


def test_channels_configured_slack(slack):
    assert alerts.channels_configured() is True


def test_channels_configured_smtp_only(no_channels, monkeypatch):
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    assert alerts.channels_configured() is True


# --- notify_failure --------------------------------------------------------


def test_failure_payload_contains_job_run_outcome_and_log_link(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    alerts.notify_failure(
        "nightly", "manual__2026-12-29", "dbt test failed", "http://airflow/log"
    )
    assert len(sent) == 1
    request = sent[0]
    assert request.method == "POST"
    payload = _payload(request)
    assert payload["job"] == "nightly"
    assert payload["run_id"] == "manual__2026-12-29"
    assert payload["outcome"] == "dbt test failed"
    assert payload["log_url"] == "http://airflow/log"
    assert payload["level"] == "failure"
    assert payload["text"]  # human-readable Slack message


def test_failure_payload_log_url_null_when_absent(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    alerts.notify_failure("nightly", "run-1", "failed")
    assert _payload(sent[0])["log_url"] is None


def test_send_failure_is_swallowed(slack, monkeypatch, caplog):
    sent = _install_opener(monkeypatch, error=OSError("connection refused"))
    with caplog.at_level(logging.WARNING):
        alerts.notify_failure("nightly", "run-1", "failed")  # must not raise
    assert len(sent) == 1
    assert any("slack notification failed" in r.getMessage() for r in _warnings(caplog))


# --- notify_warning --------------------------------------------------------


def test_warning_payload_level(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    alerts.notify_warning("nightly", "run-1", "orders is 3h stale", "http://airflow/log")
    payload = _payload(sent[0])
    assert payload["level"] == "warning"
    assert payload["job"] == "nightly"
    assert payload["run_id"] == "run-1"
    assert payload["outcome"] == "orders is 3h stale"
    assert payload["log_url"] == "http://airflow/log"


# --- unconfigured path -----------------------------------------------------


def test_unconfigured_logs_one_warning_and_does_not_raise(no_channels, monkeypatch, caplog):
    sent = _install_opener(monkeypatch)
    with caplog.at_level(logging.WARNING):
        alerts.notify_failure("nightly", "run-1", "failed")
    assert sent == []
    unconfigured = [r for r in _warnings(caplog) if "unconfigured" in r.getMessage()]
    assert len(unconfigured) == 1  # exactly one warning, then return
    assert unconfigured[0].name == "offtake.alerts"


def test_unconfigured_failure_callback_warns_exactly_once(no_channels, monkeypatch, caplog):
    sent = _install_opener(monkeypatch)
    with caplog.at_level(logging.WARNING):
        alerts.failure_callback(_context(try_number=2, max_tries=1))
    assert sent == []
    unconfigured = [r for r in _warnings(caplog) if "unconfigured" in r.getMessage()]
    assert len(unconfigured) == 1


def test_smtp_only_skips_webhook_without_unconfigured_warning(no_channels, monkeypatch, caplog):
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    sent = _install_opener(monkeypatch)
    with caplog.at_level(logging.WARNING):
        alerts.notify_failure("nightly", "run-1", "failed")
    assert sent == []
    assert not any("unconfigured" in r.getMessage() for r in _warnings(caplog))


# --- failure_callback ------------------------------------------------------


def _context(try_number, max_tries, **extra):
    ti = SimpleNamespace(
        dag_id="nightly",
        run_id="scheduled__2026-12-29",
        try_number=try_number,
        max_tries=max_tries,
        log_url="http://airflow/log",
    )
    return {"ti": ti, **extra}


def test_failure_callback_fires_on_final_attempt(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    alerts.failure_callback(_context(try_number=2, max_tries=1, exception=RuntimeError("boom")))
    assert len(sent) == 1
    payload = _payload(sent[0])
    assert payload["level"] == "failure"
    assert payload["job"] == "nightly"
    assert payload["run_id"] == "scheduled__2026-12-29"
    assert payload["log_url"] == "http://airflow/log"
    assert "boom" in payload["outcome"]


def test_failure_callback_silent_on_retries(slack, monkeypatch, caplog):
    sent = _install_opener(monkeypatch)
    with caplog.at_level(logging.WARNING):
        alerts.failure_callback(_context(try_number=1, max_tries=1))
        alerts.failure_callback(_context(try_number=1, max_tries=3))
    assert sent == []
    assert _warnings(caplog) == []  # silent: no alert, no log


def test_failure_callback_last_attempt_with_zero_retries(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    alerts.failure_callback(_context(try_number=1, max_tries=0))
    assert len(sent) == 1


def test_failure_callback_defensive_context(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    # no task instance at all: return silently, never raise
    alerts.failure_callback({})
    assert sent == []
    # final attempt but no job/run/log keys: notify with fallbacks
    alerts.failure_callback({"ti": SimpleNamespace(try_number=1, max_tries=0)})
    assert len(sent) == 1
    payload = _payload(sent[0])
    assert payload["job"] == "unknown"
    assert payload["run_id"] == "unknown"
    assert payload["log_url"] is None


# --- notify_signal: control-plane signal delivery (add-control-plane-alert-delivery D5) ---

_SIGNAL_DETAIL = {
    "observed": "2 of 3 checks failing",
    "threshold": "all dependency checks passing",
    "since": "2027-01-02T10:00:00+00:00",
    "endpoints": "GET /api/health/ready, GET /api/metrics",
    "resolved": False,
}


class _FakeSMTP:
    """smtplib seam: records the composed messages, performs no network."""

    sent: list = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def starttls(self):
        return None

    def login(self, user, password):
        return None

    def send_message(self, message):
        _FakeSMTP.sent.append(message)


def test_notify_signal_slack_payload_is_the_exact_contract(slack, monkeypatch):
    sent = _install_opener(monkeypatch)
    delivered = alerts.notify_signal(
        "failure", "readiness", "[failure] readiness: 2 of 3 checks failing", _SIGNAL_DETAIL
    )

    assert delivered is True
    payload = _payload(sent[0])
    assert set(payload) == {
        "text",
        "level",
        "signal",
        "observed",
        "threshold",
        "since",
        "endpoints",
        "resolved",
    }
    assert payload["level"] == "failure"
    assert payload["signal"] == "readiness"
    assert payload["observed"] == "2 of 3 checks failing"
    assert payload["since"] == "2027-01-02T10:00:00+00:00"
    assert payload["endpoints"] == "GET /api/health/ready, GET /api/metrics"
    assert payload["resolved"] is False


def test_notify_signal_message_never_carries_a_secret_value(slack, monkeypatch):
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    monkeypatch.setenv(alerts.ALERT_EMAIL_ENV, "ops@example.test")
    monkeypatch.setenv(alerts.SMTP_PASSWORD_ENV, "s3cret-smtp-password")
    monkeypatch.setattr(alerts.smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.sent.clear()
    sent = _install_opener(monkeypatch)

    alerts.notify_signal("warning", "approval_age", "approval age past threshold", _SIGNAL_DETAIL)

    serialized = json.dumps(_payload(sent[0]))
    assert "hooks.slack.test" not in serialized  # the webhook URL is never echoed
    assert "s3cret-smtp-password" not in serialized
    assert "ops@example.test" not in serialized
    email = _FakeSMTP.sent[0]
    email_text = email["Subject"] + email.get_content()
    assert "hooks.slack.test" not in email_text
    assert "s3cret-smtp-password" not in email_text


def test_notify_signal_email_only_sends_over_smtp_without_airflow(no_channels, monkeypatch):
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    monkeypatch.setenv(alerts.ALERT_EMAIL_ENV, "ops@example.test")
    monkeypatch.setattr(alerts.smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.sent.clear()
    sent = _install_opener(monkeypatch)

    delivered = alerts.notify_signal(
        "failure", "store_unavailable", "[failure] store_unavailable: 7 new", _SIGNAL_DETAIL
    )

    assert delivered is True
    assert sent == []  # no webhook: only SMTP is configured
    assert len(_FakeSMTP.sent) == 1
    message = _FakeSMTP.sent[0]
    assert message["Subject"] == "Offtake control-plane [failure] store_unavailable"
    body = message.get_content()
    assert "[failure] store_unavailable: 7 new" in body
    assert "observed: 2 of 3 checks failing" in body
    assert "GET /api/health/ready" in body
    assert "resolved: False" in body


def test_notify_signal_webhook_failure_never_raises_and_reports_undelivered(slack, monkeypatch, caplog):
    _install_opener(monkeypatch, error=OSError("connection refused"))
    with caplog.at_level(logging.WARNING):
        delivered = alerts.notify_signal("failure", "readiness", "text", _SIGNAL_DETAIL)

    assert delivered is False  # caller stays pending and retries next evaluation
    assert any("slack signal notification failed" in r.getMessage() for r in _warnings(caplog))


def test_notify_signal_partial_delivery_counts_as_delivered(slack, monkeypatch):
    # Slack rejects, SMTP accepts: True — a retry would duplicate the email.
    _install_opener(monkeypatch, error=OSError("connection refused"))
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    monkeypatch.setenv(alerts.ALERT_EMAIL_ENV, "ops@example.test")
    monkeypatch.setattr(alerts.smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.sent.clear()

    assert alerts.notify_signal("failure", "readiness", "text", _SIGNAL_DETAIL) is True
    assert len(_FakeSMTP.sent) == 1


def test_notify_signal_without_channels_returns_false_without_logging(no_channels, monkeypatch, caplog):
    sent = _install_opener(monkeypatch)
    with caplog.at_level(logging.WARNING):
        assert alerts.notify_signal("failure", "readiness", "text", _SIGNAL_DETAIL) is False
    assert sent == []  # the evaluator owns the unconfigured warning
    assert _warnings(caplog) == []
