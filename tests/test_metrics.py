"""Metrics registry unit tests (add-control-plane-observability tasks 1.1/1.2).

The exposition is pinned EXACTLY — family order, HELP text, the alert-worthy
marker, label order, and sample rendering — so format drift fails here rather
than at a scrape. The cardinality tests prove both bounds: unknown label keys
are rejected (compile-time key bound), and a raw request path can never become
a label value (bounded vocabulary at the collector).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from offtake import metrics

# Family -> (kind, labels, help, alert-worthy): the compile-time bound, pinned.
SCHEMA: dict[str, tuple[str, tuple[str, ...], bool]] = {
    "offtake_http_requests_total": (
        "counter",
        ("method", "status", "route"),
        False,
    ),
    "offtake_dependency_check": ("gauge", ("dependency",), True),
    "offtake_store_unavailable_total": ("counter", (), True),
    "offtake_approvals_pending": ("gauge", (), False),
    "offtake_approvals_oldest_pending_seconds": ("gauge", (), True),
    "offtake_develop_inflight": ("gauge", (), False),
    "offtake_develop_timeouts_total": ("counter", (), True),
    "offtake_login_throttle_trips_total": ("counter", (), False),
    "offtake_audit_write_failures_total": ("counter", (), True),
}

ALERT_WORTHY = frozenset(name for name, (_, _, alert) in SCHEMA.items() if alert)

EMPTY_EXPOSITION = """\
# HELP offtake_http_requests_total HTTP requests handled, by method, status, and route template.
# TYPE offtake_http_requests_total counter
# HELP offtake_dependency_check Latest readiness dependency check: 1 when the last evaluation passed, 0 when it failed. [alert-worthy]
# TYPE offtake_dependency_check gauge
# HELP offtake_store_unavailable_total Requests answered with a 503 store_unavailable envelope. [alert-worthy]
# TYPE offtake_store_unavailable_total counter
# HELP offtake_approvals_pending Apply runs currently parked at pending-approval.
# TYPE offtake_approvals_pending gauge
# HELP offtake_approvals_oldest_pending_seconds Age in seconds of the oldest pending approval. [alert-worthy]
# TYPE offtake_approvals_oldest_pending_seconds gauge
# HELP offtake_develop_inflight Develop executor slots currently occupied.
# TYPE offtake_develop_inflight gauge
# HELP offtake_develop_timeouts_total Develop action deadline exceeded (504 execution_timeout raised). [alert-worthy]
# TYPE offtake_develop_timeouts_total counter
# HELP offtake_login_throttle_trips_total Login and device requests rejected with a 429 throttled envelope.
# TYPE offtake_login_throttle_trips_total counter
# HELP offtake_audit_write_failures_total Audit events dropped because the audit store write failed. [alert-worthy]
# TYPE offtake_audit_write_failures_total counter
"""

POPULATED_EXPOSITION = """\
# HELP offtake_http_requests_total HTTP requests handled, by method, status, and route template.
# TYPE offtake_http_requests_total counter
offtake_http_requests_total{method="GET",status="502",route="/api/runs/{run_id}"} 2
offtake_http_requests_total{method="POST",status="200",route="/api/jobs"} 1
# HELP offtake_dependency_check Latest readiness dependency check: 1 when the last evaluation passed, 0 when it failed. [alert-worthy]
# TYPE offtake_dependency_check gauge
offtake_dependency_check{dependency="airflow"} 0
offtake_dependency_check{dependency="artifact_store"} 1
offtake_dependency_check{dependency="audit_store"} 1
# HELP offtake_store_unavailable_total Requests answered with a 503 store_unavailable envelope. [alert-worthy]
# TYPE offtake_store_unavailable_total counter
offtake_store_unavailable_total 3
# HELP offtake_approvals_pending Apply runs currently parked at pending-approval.
# TYPE offtake_approvals_pending gauge
# HELP offtake_approvals_oldest_pending_seconds Age in seconds of the oldest pending approval. [alert-worthy]
# TYPE offtake_approvals_oldest_pending_seconds gauge
offtake_approvals_oldest_pending_seconds 12.5
# HELP offtake_develop_inflight Develop executor slots currently occupied.
# TYPE offtake_develop_inflight gauge
# HELP offtake_develop_timeouts_total Develop action deadline exceeded (504 execution_timeout raised). [alert-worthy]
# TYPE offtake_develop_timeouts_total counter
# HELP offtake_login_throttle_trips_total Login and device requests rejected with a 429 throttled envelope.
# TYPE offtake_login_throttle_trips_total counter
# HELP offtake_audit_write_failures_total Audit events dropped because the audit store write failed. [alert-worthy]
# TYPE offtake_audit_write_failures_total counter
"""


@pytest.fixture(autouse=True)
def _fresh_registry() -> Iterator[None]:
    metrics.reset()
    yield
    metrics.reset()


def test_empty_registry_renders_every_family_help_and_type() -> None:
    assert metrics.render() == EMPTY_EXPOSITION


def test_populated_exposition_is_exact() -> None:
    metrics.inc("offtake_http_requests_total", method="POST", status="200", route="/api/jobs")
    for _ in range(2):
        metrics.inc("offtake_http_requests_total", method="GET", status="502", route="/api/runs/{run_id}")
    metrics.set_gauge("offtake_dependency_check", 1, dependency="artifact_store")
    metrics.set_gauge("offtake_dependency_check", 1, dependency="audit_store")
    metrics.set_gauge("offtake_dependency_check", 0, dependency="airflow")
    metrics.inc("offtake_store_unavailable_total", amount=3)
    metrics.set_gauge("offtake_approvals_oldest_pending_seconds", 12.5)
    assert metrics.render() == POPULATED_EXPOSITION


def test_alert_worthy_families_carry_the_marker_and_informational_ones_do_not() -> None:
    rendered = metrics.render()
    help_lines = [line for line in rendered.splitlines() if line.startswith("# HELP ")]
    assert len(help_lines) == len(SCHEMA)
    marked = {line.split()[2] for line in help_lines if metrics.ALERT_MARKER in line}
    assert marked == ALERT_WORTHY
    # The spec's five, named explicitly — not merely "whichever are flagged".
    assert ALERT_WORTHY == frozenset(
        {
            "offtake_dependency_check",
            "offtake_store_unavailable_total",
            "offtake_approvals_oldest_pending_seconds",
            "offtake_develop_timeouts_total",
            "offtake_audit_write_failures_total",
        }
    )


def test_family_label_schema_is_pinned() -> None:
    actual = {name: (family.kind, family.labels, family.alert_worthy) for name, family in metrics._FAMILIES.items()}
    assert actual == SCHEMA


def test_unknown_metric_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown metric"):
        metrics.inc("offtake_run_id_seconds")


def test_unknown_label_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="takes labels"):
        metrics.inc("offtake_http_requests_total", method="GET", status="200", route="/api/jobs", run_id="run-1")


def test_missing_label_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="takes labels"):
        metrics.inc("offtake_http_requests_total", method="GET", status="200")


def test_non_string_label_value_is_rejected() -> None:
    with pytest.raises(TypeError, match="must be str"):
        metrics.inc(
            "offtake_http_requests_total",
            method="GET",
            status=200,  # pyrefly: ignore[bad-argument-type]
            route="/api/jobs",
        )


def test_kind_mismatch_is_rejected() -> None:
    with pytest.raises(ValueError, match="is a gauge"):
        metrics.inc("offtake_approvals_pending")
    with pytest.raises(ValueError, match="is a counter"):
        metrics.set_gauge("offtake_store_unavailable_total", 1)


def test_get_reads_samples_and_defaults_to_none() -> None:
    assert metrics.get("offtake_store_unavailable_total") is None
    metrics.inc("offtake_store_unavailable_total")
    assert metrics.get("offtake_store_unavailable_total") == 1.0
    with pytest.raises(ValueError, match="takes labels"):
        metrics.get("offtake_dependency_check")  # its label set is mandatory


def test_route_label_ignores_the_raw_path() -> None:
    # The raw path carries run ids; the collector must not read it.
    label = metrics.route_label({"path": "/api/runs/run-abc123/logs", "route": None})
    assert label == metrics.UNMATCHED
    assert "run-abc123" not in label


def test_route_label_uses_the_matched_route_template() -> None:
    scope = {"path": "/api/runs/run-abc123/logs", "route": SimpleNamespace(path="/api/runs/{run_id}/logs")}
    assert metrics.route_label(scope) == "/api/runs/{run_id}/logs"


def test_route_label_is_stable_across_run_ids_so_one_series_counts_them() -> None:
    first = metrics.route_label({"path": "/api/runs/run-a", "route": SimpleNamespace(path="/api/runs/{run_id}")})
    second = metrics.route_label({"path": "/api/runs/run-b", "route": SimpleNamespace(path="/api/runs/{run_id}")})
    assert first == second
    metrics.inc("offtake_http_requests_total", method="GET", status="502", route=first)
    metrics.inc("offtake_http_requests_total", method="GET", status="502", route=second)
    assert metrics.get("offtake_http_requests_total", method="GET", status="502", route=first) == 2.0
    assert "run-a" not in metrics.render()
    assert "run-b" not in metrics.render()


def test_concurrent_increments_are_not_lost() -> None:
    def worker() -> None:
        for _ in range(200):
            metrics.inc("offtake_store_unavailable_total")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert metrics.get("offtake_store_unavailable_total") == 1600.0
