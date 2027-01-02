"""Tests for the control-plane alert evaluator (add-control-plane-alert-delivery).

Maps spec scenarios to tests:

    Control-plane alert-worthy signals are delivered
        Alert-worthy signal delivered          -> test_sustained_failure_alerts_exactly_once
        Informational signals never notify     -> test_informational_metrics_never_transition_a_state
    Delivery reuses the run-alerting channels
        No channels configured stays silent    -> test_unconfigured_warns_once_per_firing_condition
    Delivery triggers are sustained, deduplicated, and reversible
        Flapping dependency stays silent       -> test_flapping_dependency_recovers_silently
        Sustained failure alerts once          -> test_sustained_failure_alerts_exactly_once
        Burst bypasses the window              -> test_burst_fires_inside_one_interval
        Recovery resolves and re-arms          -> test_resolution_sends_once_and_rearms
    Notifications carry the signal and its evidence
        Approval-age alert carries evidence    -> test_approval_age_alert_carries_its_evidence
    Delivery failure never affects the control plane
        Failed send retried until delivered once -> test_failed_send_retries_and_delivers_exactly_once
    Lifecycle (design D6)
        start idempotent / daemon              -> test_start_twice_creates_one_daemon_thread
        kill switch                            -> test_disabled_starts_no_thread / test_disabled_evaluates_nothing
"""

from __future__ import annotations

import logging

import pytest

from offtake import alerts, metrics
from offtake import control_plane_alerts as cpa
from offtake.webapi import observability_routes


class _Recorder:
    """notify_signal seam: records every call; returns scripted outcomes, else True."""

    def __init__(self, outcomes=()):
        self.calls: list[dict] = []
        self._outcomes = list(outcomes)

    @property
    def delivered(self) -> int:
        return sum(1 for call in self.calls if call["delivered"])

    def __call__(self, level, signal, text, detail) -> bool:
        outcome = self._outcomes.pop(0) if self._outcomes else True
        self.calls.append(
            {"level": level, "signal": signal, "text": text, "detail": dict(detail), "delivered": outcome}
        )
        return outcome


@pytest.fixture(autouse=True)
def clean_metrics():
    metrics.reset()
    yield
    metrics.reset()


@pytest.fixture
def evaluator(monkeypatch):
    # Sources are driven through the registry directly; the real refresh would probe.
    monkeypatch.setattr(cpa, "_refresh_sources", lambda: None)
    return cpa.Evaluator()


@pytest.fixture
def notify(monkeypatch):
    monkeypatch.setenv(alerts.SLACK_WEBHOOK_ENV, "https://hooks.slack.test/services/T0/B0/XYZ")
    recorder = _Recorder()
    monkeypatch.setattr(alerts, "notify_signal", recorder)
    return recorder


@pytest.fixture
def no_notify(monkeypatch):
    for env in (alerts.SLACK_WEBHOOK_ENV, alerts.SMTP_HOST_ENV):
        monkeypatch.delenv(env, raising=False)
    recorder = _Recorder()
    monkeypatch.setattr(alerts, "notify_signal", recorder)
    return recorder


def _fail_readiness(*failed: str) -> None:
    for dependency in ("artifact_store", "audit_store", "airflow"):
        metrics.set_gauge(
            "offtake_dependency_check",
            0.0 if dependency in failed else 1.0,
            dependency=dependency,
        )


def _pass_readiness() -> None:
    _fail_readiness()


def _pass_count(evaluator) -> int:
    return sum(1 for signal in evaluator._signals.values() if signal.state == "ok")


# --- 2.1: trigger semantics -------------------------------------------------


def test_flapping_dependency_recovers_silently(evaluator, notify):
    _fail_readiness("audit_store")
    evaluator.evaluate()  # 1 of 3 consecutive failures
    evaluator.evaluate()  # 2 of 3 — recovered before the window closes
    _pass_readiness()
    evaluator.evaluate()

    assert notify.calls == []  # anti-flap window: nothing sent, nothing logged
    assert _pass_count(evaluator) == 5


def test_sustained_failure_alerts_exactly_once(evaluator, notify):
    _fail_readiness("artifact_store", "airflow")
    evaluator.evaluate()
    evaluator.evaluate()
    evaluator.evaluate()  # window (default 3) reached -> fires

    assert len(notify.calls) == 1
    call = notify.calls[0]
    assert call["signal"] == "readiness"
    assert call["level"] == "failure"

    evaluator.evaluate()  # condition persists -> dedup silence
    evaluator.evaluate()
    assert len(notify.calls) == 1


def test_burst_fires_inside_one_interval(evaluator, notify):
    metrics.inc("offtake_store_unavailable_total", 5)  # default burst is 5
    evaluator.evaluate()

    assert len(notify.calls) == 1
    assert notify.calls[0]["signal"] == "store_unavailable"
    assert notify.calls[0]["level"] == "failure"


def test_counter_below_burst_needs_the_window(evaluator, notify):
    for _ in range(3):
        metrics.inc("offtake_develop_timeouts_total", 1)
        evaluator.evaluate()

    assert len(notify.calls) == 1  # three consecutive failing intervals, no burst
    assert notify.calls[0]["level"] == "warning"


# --- 2.2: signal wiring ------------------------------------------------------


def test_informational_metrics_never_transition_a_state(evaluator, notify, caplog):
    with caplog.at_level(logging.WARNING):
        for value in (10, 20, 30):
            metrics.inc("offtake_http_requests_total", value, method="GET", status="200", route="/api/runs")
            metrics.inc("offtake_login_throttle_trips_total", value)
            metrics.set_gauge("offtake_develop_inflight", float(value))
            metrics.set_gauge("offtake_approvals_pending", float(value))
            evaluator.evaluate()

    assert notify.calls == []
    assert _pass_count(evaluator) == 5  # no signal left OK
    assert [r for r in caplog.records if r.name == "offtake.control_plane_alerts"] == []


def test_refresh_sources_calls_the_observability_helpers(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(observability_routes, "refresh_readiness", lambda: calls.append("readiness"))
    monkeypatch.setattr(observability_routes, "refresh_approval_gauges", lambda: calls.append("approvals"))

    cpa._refresh_sources()

    assert calls == ["readiness", "approvals"]


def test_readiness_route_helper_caches_the_verdict(monkeypatch, tmp_path):
    # The shared helper the evaluator relies on: probes run, gauges cache 1/0.
    monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: (_ for _ in ()).throw(OSError("down")))
    status, checks = observability_routes.refresh_readiness()

    assert status == "degraded"
    assert checks["airflow"]["status"] == "error"
    assert metrics.get("offtake_dependency_check", dependency="airflow") == 0.0
    assert metrics.get("offtake_dependency_check", dependency="artifact_store") == 1.0


# --- 2.3: levels and resolution ---------------------------------------------


@pytest.mark.parametrize(
    ("signal", "level"),
    [
        ("readiness", "failure"),
        ("store_unavailable", "failure"),
        ("audit_write_failures", "failure"),
        ("approval_age", "warning"),
        ("develop_timeouts", "warning"),
    ],
)
def test_levels_follow_d4(evaluator, notify, signal, level):
    is_counter = signal in cpa._COUNTER_SIGNALS
    if signal == "readiness":
        _fail_readiness("audit_store")
    elif signal == "approval_age":
        metrics.set_gauge("offtake_approvals_oldest_pending_seconds", cpa.DEFAULT_APPROVAL_AGE_SECONDS + 1)
    for _ in range(3):
        if is_counter:
            # Keep the condition failing across passes: a quiet interval is a
            # recovery (and would send a resolution), not dedup silence.
            metrics.inc(cpa._COUNTER_SIGNALS[signal][0], 5)  # burst path fires on the first pass
        evaluator.evaluate()

    assert [call["level"] for call in notify.calls] == [level]
    assert notify.calls[0]["signal"] == signal


def test_resolution_sends_once_and_rearms(evaluator, notify):
    _fail_readiness("artifact_store")
    for _ in range(3):
        evaluator.evaluate()
    assert len(notify.calls) == 1

    _pass_readiness()
    evaluator.evaluate()  # recovery -> exactly one resolution
    assert len(notify.calls) == 2
    resolution = notify.calls[1]
    assert resolution["detail"]["resolved"] is True
    assert resolution["detail"]["since"] is not None  # carries the original onset

    _fail_readiness("artifact_store")  # re-armed: the signal can fire again
    for _ in range(3):
        evaluator.evaluate()
    assert len(notify.calls) == 3
    assert notify.calls[2]["detail"]["resolved"] is False


def test_approval_age_alert_carries_its_evidence(evaluator, notify, monkeypatch):
    monkeypatch.setenv(cpa.APPROVAL_AGE_ENV, "3600")
    metrics.set_gauge("offtake_approvals_oldest_pending_seconds", 4000.0)
    for _ in range(3):
        evaluator.evaluate()

    assert len(notify.calls) == 1
    call = notify.calls[0]
    assert call["signal"] == "approval_age"
    assert call["level"] == "warning"
    detail = call["detail"]
    assert detail["observed"] == "4000s"
    assert detail["threshold"] == "3600s"
    assert detail["since"] is not None
    assert "T" in str(detail["since"])
    assert detail["endpoints"] == cpa.ENDPOINTS
    assert "GET /api/health/ready" in call["text"]


# --- 2.4: retry semantics ----------------------------------------------------


def test_failed_send_retries_and_delivers_exactly_once(evaluator, notify, monkeypatch):
    notify._outcomes[:] = [False, True]  # first attempt fails, retry succeeds
    _fail_readiness("artifact_store")
    for _ in range(3):
        evaluator.evaluate()  # third pass attempts the fire -> undelivered, stays pending

    assert len(notify.calls) == 1
    assert notify.delivered == 0

    evaluator.evaluate()  # condition persists -> retry, delivered now
    assert len(notify.calls) == 2
    assert notify.delivered == 1

    evaluator.evaluate()  # FIRED: dedup silence, no duplicate
    evaluator.evaluate()
    assert len(notify.calls) == 2


# --- 3.2: unconfigured behavior ---------------------------------------------


def test_unconfigured_warns_once_per_firing_condition(evaluator, no_notify, caplog):
    _fail_readiness("artifact_store")
    with caplog.at_level(logging.WARNING):
        for _ in range(6):
            evaluator.evaluate()

    warnings = [r for r in caplog.records if "unconfigured" in r.getMessage()]
    assert len(warnings) == 1  # once per firing condition, not per interval
    assert warnings[0].name == "offtake.control_plane_alerts"
    assert no_notify.calls == []  # nothing sent


# --- 3.3: kill switch --------------------------------------------------------


def test_disabled_evaluates_nothing(evaluator, no_notify, monkeypatch, caplog):
    monkeypatch.setenv(cpa.ENABLED_ENV, "false")
    monkeypatch.setattr(cpa, "_refresh_sources", lambda: (_ for _ in ()).throw(AssertionError("refreshed while off")))
    _fail_readiness("artifact_store")
    with caplog.at_level(logging.DEBUG):
        for _ in range(4):
            evaluator.evaluate()

    assert no_notify.calls == []
    assert [r for r in caplog.records if r.name == "offtake.control_plane_alerts"] == []


def test_enabled_default_is_on(monkeypatch):
    monkeypatch.delenv(cpa.ENABLED_ENV, raising=False)
    assert cpa.enabled() is True


# --- 3.1: lifecycle ----------------------------------------------------------


def test_start_twice_creates_one_daemon_thread(monkeypatch):
    monkeypatch.setattr(cpa, "_thread", None)
    monkeypatch.setenv(cpa.ENABLED_ENV, "true")

    cpa.start(interval_s=3600)
    first = cpa._thread
    assert first is not None
    assert first.is_alive()
    assert first.daemon  # shutdown never blocks on it: no join anywhere
    assert first.name == "control-plane-alerts"

    cpa.start(interval_s=3600)  # idempotent: no second thread
    assert cpa._thread is first


def test_disabled_starts_no_thread(monkeypatch):
    monkeypatch.setattr(cpa, "_thread", None)
    monkeypatch.setenv(cpa.ENABLED_ENV, "0")

    cpa.start(interval_s=3600)

    assert cpa._thread is None
