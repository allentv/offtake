"""Contract tests for the shipped Grafana dashboards (add-grafana-opentelemetry-integration D2).

Maps spec scenarios to tests:

    Dashboards query only real metrics        -> test_dashboards_query_only_real_metrics
    Every exposed family has a panel          -> test_every_registry_family_is_queried
    Dashboard files are machine-readable      -> test_dashboards_are_machine_readable_with_unique_uids
    Alert-worthy panels marked                -> test_alert_worthy_panel_set_matches_classification
    Informational panels unmarked             -> test_informational_panels_carry_no_marking
    Contract change updates dashboards atomically
        (renames are breaking)                -> test_contract_fails_when_a_family_is_renamed
                                                 + test_contract_fails_on_an_unknown_metric

The registry (`offtake.metrics`) is the single source of truth for family
names, label keys, and the alert-worthy classification — the contract test
fails CI until the dashboards follow it, never the other way (design D2).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from offtake import metrics

DASHBOARDS = Path("deploy/grafana/dashboards")

# Metric identifiers inside a PromQL expression.
_METRIC_RE = re.compile(r"\bofftake_[a-z0-9_]+\b")
# `sum by (a, b) (...)` label aggregations and `metric{a="x"}` matchers.
_BY_RE = re.compile(r"\bby\s*\(([^)]*)\)")
_MATCHED_FAMILY_RE = re.compile(r"(\bofftake_[a-z0-9_]+)\s*\{([^}]*)\}")
_LABEL_KEY_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=~|!~|!=|=)")


def _load() -> list[dict]:
    documents = [json.loads(path.read_text()) for path in sorted(DASHBOARDS.glob("*.json"))]
    assert documents, f"no dashboards found under {DASHBOARDS}"
    return documents


def _panels(documents: list[dict]) -> list[dict]:
    return [panel for document in documents for panel in document["panels"]]


def _exprs(documents: list[dict]) -> list[str]:
    return [target["expr"] for panel in _panels(documents) for target in panel["targets"]]


def _families_in(expr: str) -> set[str]:
    return set(_METRIC_RE.findall(expr))


def _labels_in(expr: str) -> dict[str, set[str]]:
    """Label keys an expression holds, per family it references."""
    labels: dict[str, set[str]] = {}
    for clause in _BY_RE.findall(expr):
        for family in _families_in(expr):
            labels.setdefault(family, set()).update(part.strip() for part in clause.split(",") if part.strip())
    for family, braces in _MATCHED_FAMILY_RE.findall(expr):
        labels.setdefault(family, set()).update(_LABEL_KEY_RE.findall(braces))
    return labels


def _registry() -> tuple[dict[str, set[str]], set[str]]:
    """(family -> label keys, alert-worthy families) from the metrics registry."""
    families = {name: set(family.labels) for name, family in metrics._FAMILIES.items()}
    help_text = dict(re.findall(r"^# HELP (\S+) (.*)$", metrics.render(), re.MULTILINE))
    assert set(help_text) == set(families), "render() must expose every declared family"
    alert_worthy = {name for name, help_line in help_text.items() if metrics.ALERT_MARKER in help_line}
    return families, alert_worthy


def _assert_contract(exprs: list[str], families: dict[str, set[str]], alert_worthy: set[str]) -> None:
    """Design D2: every referenced name resolves, every family is queried,
    and every referenced label key exists on its family."""
    referenced: set[str] = set()
    for expr in exprs:
        names = _families_in(expr)
        unknown = names - set(families)
        assert not unknown, f"dashboard references unknown metric(s): {sorted(unknown)}"
        referenced |= names
        for family, keys in _labels_in(expr).items():
            assert keys <= families[family], (
                f"dashboard references unknown label key(s) {sorted(keys - families[family])} "
                f"on {family}"
            )
    missing = set(families) - referenced
    assert not missing, f"metric family has no panel: {sorted(missing)}"
    assert alert_worthy <= set(families), "alert-worthy set must be a subset of the registry"


# --- 1.1: machine-readable files, unique UIDs -------------------------------


def test_dashboards_are_machine_readable_with_unique_uids():
    documents = _load()
    uids = [document["uid"] for document in documents]
    assert len(uids) == len(set(uids)), f"duplicate dashboard UIDs: {uids}"
    for document in documents:
        assert document["title"], "every dashboard needs a title"
        assert document["schemaVersion"] >= 36, f"stale schemaVersion in {document['uid']}"
        assert document["panels"], f"{document['uid']} has no panels"
        seen_ids: set[int] = set()
        for panel in document["panels"]:
            assert panel["id"] not in seen_ids, f"panel id {panel['id']} repeated in {document['uid']}"
            seen_ids.add(panel["id"])
            assert panel["title"], f"panel without a title in {document['uid']}"
            assert panel["type"], f"panel without a type in {document['uid']}"
            assert {"x", "y", "w", "h"} <= set(panel["gridPos"]), f"bad gridPos in {document['uid']}"
            assert panel["targets"], f"panel {panel['title']!r} has no query"


# --- 1.2: the stability contract --------------------------------------------


def test_dashboards_query_only_real_metrics():
    families, alert_worthy = _registry()
    _assert_contract(_exprs(_load()), families, alert_worthy)


def test_every_registry_family_is_queried():
    # Same contract, exercised per direction for a precise failure message.
    families, alert_worthy = _registry()
    _assert_contract(_exprs(_load()), families, alert_worthy)
    assert set().union(*(_families_in(expr) for expr in _exprs(_load()))) == set(families)


def test_contract_fails_on_an_unknown_metric():
    families = {"offtake_real_total": set()}
    with pytest.raises(AssertionError, match="unknown metric"):
        _assert_contract(["increase(offtake_ghost_total[5m])"], families, set())


def test_contract_fails_when_a_family_is_renamed():
    # A registry rename without a dashboard update is the breaking change
    # the requirement pins: the old name in the JSON must fail.
    renamed = {"offtake_store_unavailable_total_renamed": set()}
    with pytest.raises(AssertionError, match="unknown metric"):
        _assert_contract(["increase(offtake_store_unavailable_total[5m])"], renamed, set())


def test_contract_fails_on_an_unknown_label_key():
    families = {"offtake_http_requests_total": {"method", "status", "route"}}
    with pytest.raises(AssertionError, match="unknown label key"):
        _assert_contract(["sum by (tenant) (offtake_http_requests_total)"], families, set())


def test_contract_fails_when_a_family_has_no_panel():
    families = {"offtake_a_total": set(), "offtake_b_total": set()}
    with pytest.raises(AssertionError, match="no panel"):
        _assert_contract(["offtake_a_total"], families, set())


# --- 1.3: panel marking follows the classification --------------------------


def _panel_marked(panel: dict) -> bool:
    """An alert-oriented marking is a thresholds list with a value step
    beyond the base color (design D1: thresholds, not annotations)."""
    steps = panel.get("fieldConfig", {}).get("defaults", {}).get("thresholds", {}).get("steps", [])
    return len(steps) >= 2


def _family_marking(documents: list[dict]) -> dict[str, bool]:
    """family -> whether any panel querying it is alert-marked."""
    marked: dict[str, bool] = {}
    for panel in _panels(documents):
        for expr in panel["targets"]:
            for family in _families_in(expr["expr"]):
                marked[family] = marked.get(family, False) or _panel_marked(panel)
    return marked


def test_alert_worthy_panel_set_matches_classification():
    documents = _load()
    families, alert_worthy = _registry()
    marking = _family_marking(documents)

    # Both directions: every alert-worthy family marked, and nothing else is.
    assert {name for name, is_marked in marking.items() if is_marked} == alert_worthy
    assert set(marking) == set(families), "every family must appear in some panel"


def test_informational_panels_carry_no_marking():
    documents = _load()
    _, alert_worthy = _registry()
    marking = _family_marking(documents)
    informational = set(marking) - alert_worthy
    # Spec scenario names request counts, develop in-flight, and throttle trips.
    assert {"offtake_http_requests_total", "offtake_develop_inflight", "offtake_login_throttle_trips_total"} <= informational
    assert not {name for name in informational if marking[name]}, (
        f"informational family wrongly marked: {sorted(name for name in informational if marking[name])}"
    )
