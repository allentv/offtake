"""Prometheus text exposition over a fixed metric set (add-control-plane-observability D3/D6).

Stdlib only — the dependency list in AGENTS.md is closed and this change adds
no amendment, so the registry is one lock over a name -> sample map plus a
~30-line renderer for the four line shapes of the text exposition format
(version 0.0.4).

Cardinality is bounded at compile time on both axes:

* **label keys** — families and their label sets are declared in
  ``_FAMILIES``; an unknown metric name, an unknown or missing label key, or
  a non-string value raises, so no call site can invent a series;
* **label values** — call sites feed only bounded vocabularies. Raw request
  paths must never become label values: :func:`route_label` is the one
  collector for the ``route`` label and it reads only the matched route
  template, falling back to the fixed ``UNMATCHED`` for 404s, so run ids and
  usernames in a URL can never reach the exposition.

The five alert-worthy families of the spec carry ``ALERT_MARKER`` at the end
of their HELP line, making the classification visible exactly where an
operator meets the metrics (D6).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any, NamedTuple

__all__ = [
    "ALERT_MARKER",
    "UNMATCHED",
    "get",
    "inc",
    "render",
    "reset",
    "route_label",
    "set_gauge",
]

ALERT_MARKER = " [alert-worthy]"
#: Fixed fallback for requests that matched no route (404/405) — a raw path
#: is never a label value, so unmatched traffic still counts, bounded.
UNMATCHED = "<unmatched>"


class _Family(NamedTuple):
    kind: str  # "counter" | "gauge"
    labels: tuple[str, ...]
    help: str
    alert_worthy: bool


# The complete metric set. Adding a family or a label key is a spec change
# ("the metric set is named and bounded"), never an inline tweak.
_FAMILIES: dict[str, _Family] = {
    "offtake_http_requests_total": _Family(
        "counter",
        ("method", "status", "route"),
        "HTTP requests handled, by method, status, and route template.",
        False,
    ),
    "offtake_dependency_check": _Family(
        "gauge",
        ("dependency",),
        "Latest readiness dependency check: 1 when the last evaluation passed, 0 when it failed.",
        True,
    ),
    "offtake_store_unavailable_total": _Family(
        "counter",
        (),
        "Requests answered with a 503 store_unavailable envelope.",
        True,
    ),
    "offtake_approvals_pending": _Family(
        "gauge",
        (),
        "Apply runs currently parked at pending-approval.",
        False,
    ),
    "offtake_approvals_oldest_pending_seconds": _Family(
        "gauge",
        (),
        "Age in seconds of the oldest pending approval.",
        True,
    ),
    "offtake_develop_inflight": _Family(
        "gauge",
        (),
        "Develop executor slots currently occupied.",
        False,
    ),
    "offtake_develop_timeouts_total": _Family(
        "counter",
        (),
        "Develop action deadline exceeded (504 execution_timeout raised).",
        True,
    ),
    "offtake_login_throttle_trips_total": _Family(
        "counter",
        (),
        "Login and device requests rejected with a 429 throttled envelope.",
        False,
    ),
    "offtake_audit_write_failures_total": _Family(
        "counter",
        (),
        "Audit events dropped because the audit store write failed.",
        True,
    ),
}

_SAMPLES: dict[tuple[str, tuple[str, ...]], float] = {}
_LOCK = threading.Lock()


def _family(name: str) -> _Family:
    family = _FAMILIES.get(name)
    if family is None:
        raise ValueError(f"unknown metric: {name!r}")
    return family


def _key(family: _Family, name: str, labels: dict[str, str]) -> tuple[str, tuple[str, ...]]:
    if set(labels) != set(family.labels):
        raise ValueError(f"{name} takes labels {family.labels}, got {tuple(labels)}")
    for value in labels.values():
        if not isinstance(value, str):
            raise TypeError(f"label values must be str, got {type(value).__name__}")
    return name, tuple(labels[key] for key in family.labels)


def inc(name: str, amount: float = 1.0, **labels: str) -> None:
    """Bump a counter sample (labels must be the family's exact label set)."""
    family = _family(name)
    if family.kind != "counter":
        raise ValueError(f"{name} is a gauge; use set_gauge")
    key = _key(family, name, labels)
    with _LOCK:
        _SAMPLES[key] = _SAMPLES.get(key, 0.0) + amount


def set_gauge(name: str, value: float, **labels: str) -> None:
    """Set a gauge sample (labels must be the family's exact label set)."""
    family = _family(name)
    if family.kind != "gauge":
        raise ValueError(f"{name} is a counter; use inc")
    key = _key(family, name, labels)
    with _LOCK:
        _SAMPLES[key] = float(value)


def get(name: str, **labels: str) -> float | None:
    """The current sample value, or None when the series was never set."""
    key = _key(_family(name), name, labels)
    with _LOCK:
        return _SAMPLES.get(key)


def reset() -> None:
    """Drop every sample, keeping the declared families (test seam)."""
    with _LOCK:
        _SAMPLES.clear()


def route_label(scope: Mapping[str, Any]) -> str:
    """The ``route`` label for a request scope: matched template, else ``UNMATCHED``.

    The raw ``scope["path"]`` is deliberately never read — an unmatched path
    carries run ids and user input, and only the route template is bounded.
    """
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and path else UNMATCHED


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _number(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def render() -> str:
    """The full exposition text: every family's HELP/TYPE pair, then its samples.

    Families with no samples still render HELP/TYPE (a scrape sees the whole
    vocabulary, empty registries included); samples sort by label tuple so
    output is deterministic.
    """
    with _LOCK:
        samples = dict(_SAMPLES)
    lines: list[str] = []
    for name, family in _FAMILIES.items():
        marker = ALERT_MARKER if family.alert_worthy else ""
        lines.append(f"# HELP {name} {family.help}{marker}")
        lines.append(f"# TYPE {name} {family.kind}")
        rows = sorted((label_values, value) for (sampled, label_values), value in samples.items() if sampled == name)
        for label_values, value in rows:
            if family.labels:
                labels = ",".join(f'{key}="{_escape(v)}"' for key, v in zip(family.labels, label_values))
                lines.append(f"{name}{{{labels}}} {_number(value)}")
            else:
                lines.append(f"{name} {_number(value)}")
    return "".join(f"{line}\n" for line in lines)
