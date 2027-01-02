"""Control-plane alert evaluation and delivery (add-control-plane-alert-delivery D3/D4/D6).

An in-process evaluator watches the five alert-worthy signals
`control-plane-observability` classifies and delivers them through the
channels run alerting already uses (`offtake.alerts`), with anti-flap
triggers: per-signal `OK -> PENDING -> FIRED -> OK` state machines over a
fixed evaluation interval, a consecutive-evaluation window, a per-interval
burst fast path, and exactly one resolution message on recovery.

Freshness comes from reading the sibling's state in-process (design D6):
the readiness cache and the approval-age gauge are refreshed through the
observability route module's own helpers — no HTTP self-scrape, no auth
round-trip — while counters are read straight from the metric registry.

Delivery is strictly best-effort: a failed send is a warning that leaves
the signal pending for a retry on the next evaluation, and nothing this
module does runs in a request path. With no channel configured the
evaluator still evaluates but sends nothing, warning once per firing
condition; `OFFTAKE_ALERTS_ENABLED=false` disables evaluation entirely.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import NamedTuple

from . import alerts, metrics

log = logging.getLogger(__name__)

ENABLED_ENV = "OFFTAKE_ALERTS_ENABLED"
INTERVAL_ENV = "OFFTAKE_ALERT_INTERVAL_SECONDS"
SUSTAINED_ENV = "OFFTAKE_ALERT_SUSTAINED_EVALS"
BURST_ENV = "OFFTAKE_ALERT_BURST_COUNT"
APPROVAL_AGE_ENV = "OFFTAKE_ALERT_APPROVAL_AGE_SECONDS"

DEFAULT_INTERVAL_SECONDS = 60.0
DEFAULT_SUSTAINED_EVALS = 3
DEFAULT_BURST_COUNT = 5
DEFAULT_APPROVAL_AGE_SECONDS = 3600.0

#: The "where to look" pointer every message ends with (D5).
ENDPOINTS = "GET /api/health/ready, GET /api/metrics"

#: The readiness endpoint's dependency checks, in its own vocabulary (D3).
_DEPENDENCIES = ("artifact_store", "audit_store", "airflow")

#: Counter signals: metric family -> level (D3/D4).
_COUNTER_SIGNALS: dict[str, tuple[str, str]] = {
    "store_unavailable": ("offtake_store_unavailable_total", "failure"),
    "audit_write_failures": ("offtake_audit_write_failures_total", "failure"),
    "develop_timeouts": ("offtake_develop_timeouts_total", "warning"),
}

_SIGNAL_NAMES = ("readiness", "store_unavailable", "approval_age", "audit_write_failures", "develop_timeouts")

_OK = "ok"
_PENDING = "pending"
_FIRED = "fired"


def enabled() -> bool:
    """The `OFFTAKE_ALERTS_ENABLED` kill-switch — default on (design Migration Plan)."""
    value = (os.environ.get(ENABLED_ENV) or "true").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _env_number(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        log.warning("invalid %s=%r — using default %s", name, raw, default)
        return default


def _refresh_sources() -> None:
    """Fresh sibling state for one evaluation (D6).

    Deferred import: `webapi`'s package init reaches this module through
    `webapi.server`, so the route helpers resolve at call time.
    """
    from .webapi import observability_routes

    observability_routes.refresh_readiness()
    observability_routes.refresh_approval_gauges()


class _Observation(NamedTuple):
    """One signal's state for this evaluation (D5 message-contract fields)."""

    name: str
    level: str
    failing: bool
    observed: str
    threshold: str
    burst_met: bool


class _Signal:
    __slots__ = ("consecutive", "last", "since", "state", "warned")

    def __init__(self) -> None:
        self.state = _OK
        self.consecutive = 0
        self.since: str | None = None
        self.warned = False
        self.last = 0.0  # counter baseline; survives re-arms, only reset()s keep state

    def arm(self) -> None:
        """Enter PENDING from OK with a fresh onset timestamp."""
        self.state = _PENDING
        self.consecutive = 0
        self.since = datetime.now(UTC).isoformat(timespec="seconds")
        self.warned = False

    def rearm(self) -> None:
        """Back to OK: silent recovery or a delivered resolution (D3 re-arm)."""
        self.state = _OK
        self.consecutive = 0
        self.since = None
        self.warned = False


class Evaluator:
    """The five per-signal state machines; :meth:`evaluate` is one full pass."""

    def __init__(self) -> None:
        self._signals = {name: _Signal() for name in _SIGNAL_NAMES}

    def evaluate(self) -> None:
        """One evaluation pass: refresh sources, observe, step every signal."""
        if not enabled():
            return
        sustained = max(int(_env_number(SUSTAINED_ENV, float(DEFAULT_SUSTAINED_EVALS))), 1)
        burst = max(int(_env_number(BURST_ENV, float(DEFAULT_BURST_COUNT))), 1)
        interval = _env_number(INTERVAL_ENV, DEFAULT_INTERVAL_SECONDS)
        age_threshold = _env_number(APPROVAL_AGE_ENV, DEFAULT_APPROVAL_AGE_SECONDS)
        _refresh_sources()
        for observation in self._observe(sustained, burst, interval, age_threshold):
            self._step(observation, sustained)

    def _observe(self, sustained: int, burst: int, interval: float, age_threshold: float) -> Iterator[_Observation]:
        failed = [dep for dep in _DEPENDENCIES if metrics.get("offtake_dependency_check", dependency=dep) == 0.0]
        yield _Observation(
            "readiness",
            "failure",
            bool(failed),
            f"{len(failed)} of 3 checks failing",
            "all dependency checks passing",
            False,
        )

        age = metrics.get("offtake_approvals_oldest_pending_seconds")
        yield _Observation(
            "approval_age",
            "warning",
            age is not None and age > age_threshold,
            "no approval pending" if age is None else f"{age:.0f}s",
            f"{age_threshold:g}s",
            False,
        )

        for name, (metric, level) in _COUNTER_SIGNALS.items():
            signal = self._signals[name]
            current = metrics.get(metric) or 0.0
            delta = max(current - signal.last, 0.0)
            signal.last = current
            yield _Observation(
                name,
                level,
                delta > 0,
                f"{delta:g} new events in the last interval",
                f"{sustained} consecutive evaluations or {burst} events per {interval:g}s",
                delta >= burst,
            )

    def _step(self, observation: _Observation, sustained: int) -> None:
        signal = self._signals[observation.name]
        if signal.state == _FIRED:
            if not observation.failing:
                self._resolve(observation, signal)
            return  # dedup: FIRED stays silent while the condition persists
        if not observation.failing:
            if signal.state == _PENDING:
                signal.rearm()  # recovered inside the anti-flap window: silent (D3)
            return
        if signal.state == _OK:
            signal.arm()
        signal.consecutive += 1
        if observation.burst_met or signal.consecutive >= sustained:
            self._fire(observation, signal)

    def _fire(self, observation: _Observation, signal: _Signal) -> None:
        if not alerts.channels_configured():
            if not signal.warned:
                log.warning(
                    "alerting is unconfigured: set %s and/or %s; skipping control-plane %s notification",
                    alerts.SLACK_WEBHOOK_ENV,
                    alerts.SMTP_HOST_ENV,
                    observation.name,
                )
                signal.warned = True
            return
        text = (
            f"[{observation.level}] control-plane signal {observation.name}: {observation.observed} "
            f"(threshold {observation.threshold}, since {signal.since}) — see {ENDPOINTS}"
        )
        detail = _detail(observation, signal, resolved=False)
        if alerts.notify_signal(observation.level, observation.name, text, detail):
            signal.state = _FIRED
            signal.warned = False
        # else: delivery failed — stay PENDING, retry on the next evaluation (D3).

    def _resolve(self, observation: _Observation, signal: _Signal) -> None:
        if not alerts.channels_configured():
            signal.rearm()  # nothing configured to tell: re-arm silently
            return
        text = (
            f"[{observation.level}] resolved: control-plane signal {observation.name}: "
            f"{observation.observed} (since {signal.since}) — see {ENDPOINTS}"
        )
        detail = _detail(observation, signal, resolved=True)
        if alerts.notify_signal(observation.level, observation.name, text, detail):
            signal.rearm()
        # else: the resolution stays pending and retries next evaluation (D3).


def _detail(observation: _Observation, signal: _Signal, *, resolved: bool) -> dict[str, object]:
    """The bounded evidence fields of the message contract (D5)."""
    return {
        "observed": observation.observed,
        "threshold": observation.threshold,
        "since": signal.since,
        "endpoints": ENDPOINTS,
        "resolved": resolved,
    }


_evaluator = Evaluator()
_thread: threading.Thread | None = None
_thread_lock = threading.Lock()


def start(interval_s: float | None = None) -> None:
    """Start the evaluation loop — idempotent daemon thread (D6).

    A live thread is never duplicated; when `OFFTAKE_ALERTS_ENABLED` is off
    at call time nothing starts. The loop sleeps first, so the first pass
    lands one interval after boot, and shutdown never blocks on it
    (daemon thread, no join).
    """
    global _thread
    with _thread_lock:
        if not enabled():
            return
        if _thread is not None and _thread.is_alive():
            return
        interval = interval_s if interval_s is not None else _env_number(INTERVAL_ENV, DEFAULT_INTERVAL_SECONDS)

        def _loop() -> None:
            while True:
                time.sleep(interval)
                try:
                    _evaluator.evaluate()
                except Exception as exc:  # noqa: BLE001 — a failed pass must not kill the loop
                    log.warning("control-plane alert evaluation failed: %s", exc)

        _thread = threading.Thread(target=_loop, name="control-plane-alerts", daemon=True)
        _thread.start()
