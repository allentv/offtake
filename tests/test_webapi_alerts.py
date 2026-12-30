"""In-process tests for the notification-settings endpoints (add-notification-settings).

No sockets: the channels payload is pure env presence and the send helpers
are mocked, so nothing dials out.
"""

import json

import pytest

from offtake import alerts
from offtake.webapi import route_request


def get(path: str) -> tuple[int, dict]:
    return route_request("GET", path)


def post(path: str) -> tuple[int, dict]:
    return route_request("POST", path)


@pytest.fixture
def no_channels(monkeypatch: pytest.MonkeyPatch):
    """Every alert env var absent — compose sets "" when the .env var is absent."""
    for name in (
        alerts.SLACK_WEBHOOK_ENV,
        alerts.SMTP_HOST_ENV,
        alerts.ALERT_EMAIL_ENV,
        "AIRFLOW__SMTP__SMTP_USER",
        "AIRFLOW__SMTP__SMTP_PASSWORD",
        "AIRFLOW__SMTP__SMTP_MAIL_FROM",
    ):
        monkeypatch.delenv(name, raising=False)


# --- GET /api/alerts/channels -----------------------------------------------


def test_both_channels_configured(no_channels, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, "https://hooks.slack.test/services/T0/B0/XYZ")
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    status, payload = get("/api/alerts/channels")
    assert status == 200
    assert payload == {"slack": True, "email": True}


def test_partially_configured_slack_only(no_channels, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, "https://hooks.slack.test/services/T0/B0/XYZ")
    _, payload = get("/api/alerts/channels")
    assert payload == {"slack": True, "email": False}


def test_partially_configured_email_only(no_channels, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    _, payload = get("/api/alerts/channels")
    assert payload == {"slack": False, "email": True}


def test_unconfigured_payload_is_both_false(no_channels):
    status, payload = get("/api/alerts/channels")
    assert status == 200
    assert payload == {"slack": False, "email": False}


def test_no_env_value_ever_appears_in_payload(no_channels, monkeypatch: pytest.MonkeyPatch):
    """The payload is presence booleans only — no webhook, host, credential, or address."""
    secrets = {
        alerts.SLACK_WEBHOOK_ENV: "https://hooks.slack.test/services/T0/B0/XYZ",
        alerts.SMTP_HOST_ENV: "mail.example.test",
        alerts.ALERT_EMAIL_ENV: "oncall@example.com",
        "AIRFLOW__SMTP__SMTP_USER": "bot@example.com",
        "AIRFLOW__SMTP__SMTP_PASSWORD": "hunter2",
        "AIRFLOW__SMTP__SMTP_MAIL_FROM": "offtake@example.com",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    _, payload = get("/api/alerts/channels")
    assert set(payload) == {"slack", "email"}
    assert all(isinstance(value, bool) for value in payload.values())
    serialized = json.dumps(payload)
    for value in secrets.values():
        assert value not in serialized


def test_channels_rejects_post_with_405_envelope():
    status, payload = post("/api/alerts/channels")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


# --- POST /api/alerts/test ---------------------------------------------------


def test_unconfigured_rejected_with_unconfigured_envelope_and_nothing_sent(
    no_channels, monkeypatch: pytest.MonkeyPatch
):
    """Spec scenario: unconfigured rejected — envelope out, zero sends."""

    def _unexpected(*_args, **_kwargs):
        raise AssertionError("send helper called while unconfigured")

    monkeypatch.setattr(alerts, "_post_json", _unexpected)
    monkeypatch.setattr(alerts, "_send_test_email", _unexpected)
    status, payload = post("/api/alerts/test")
    assert status == 400
    assert payload["error"]["code"] == "unconfigured"


def test_test_delivered_reports_slack_success(no_channels, monkeypatch: pytest.MonkeyPatch):
    """Spec scenario: test delivered — the response reports success for the channel."""
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, "https://hooks.slack.test/services/T0/B0/XYZ")
    sent_payloads: list[dict] = []

    def _record(webhook: str, payload: dict) -> None:
        sent_payloads.append(payload)

    monkeypatch.setattr(alerts, "_post_json", _record)
    status, payload = post("/api/alerts/test")
    assert status == 200
    assert payload == {"sent": {"slack": True}, "failed": {}}
    assert len(sent_payloads) == 1
    assert "test" in sent_payloads[0]["text"].lower()


def test_channel_failure_reported_while_other_channel_still_sends(
    no_channels, monkeypatch: pytest.MonkeyPatch
):
    """Spec scenario: a rejecting channel is reported; the rest still send."""
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, "https://hooks.slack.test/services/T0/B0/XYZ")
    monkeypatch.setenv(alerts.SMTP_HOST_ENV, "mail.example.test")
    monkeypatch.setenv(alerts.ALERT_EMAIL_ENV, "oncall@example.com")
    emailed: list[str] = []

    def _reject(_webhook: str, _payload: dict) -> None:
        raise OSError("connection refused")

    def _email() -> None:
        emailed.append("oncall@example.com")

    monkeypatch.setattr(alerts, "_post_json", _reject)
    monkeypatch.setattr(alerts, "_send_test_email", _email)
    status, payload = post("/api/alerts/test")
    assert status == 200
    assert payload["sent"] == {"email": True}
    assert set(payload["failed"]) == {"slack"}
    assert "connection refused" in payload["failed"]["slack"]
    assert emailed == ["oncall@example.com"]


def test_test_rejects_get_with_405_envelope():
    status, payload = get("/api/alerts/test")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"