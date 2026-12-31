"""Task runtime helpers: freshness post-step reporting + chain outcome (D5).

Split out of ``offtake.orchestrators.airflow`` (the facade re-exports every
name, so all existing imports keep working).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from offtake import alerts

_LOG = logging.getLogger(__name__)


def _result_names(entries: list[dict]) -> str:
    return ", ".join(str(entry.get("name", "unknown")) for entry in entries)


def _status(entry: dict) -> str:
    """Normalize a result status for comparison.

    dbt-oss 2.x writes capitalized statuses (``Pass``/``Warn``/``Error``) to
    ``target/freshness.json``; compare case-insensitively either way.
    """
    status = entry.get("status")
    return status.strip().lower() if isinstance(status, str) else ""


def report_freshness_results(freshness_path: str | Path, job_name: str, run_id: str) -> None:
    """Post-step after a successful ``dbt freshness`` (design D5).

    Warn-level results send one warning notification through the configured
    channels; error-level results raise so this task fails and its failure
    alert fires — dbt itself exits non-zero on error-level breaches, so this
    covers the case where it doesn't. A missing or malformed results file logs
    a warning and continues: the report step never fails a run on its own.
    """
    path = Path(freshness_path)
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:  # missing file, bad JSON, bad UTF-8
        _LOG.warning("freshness results unreadable at %s: %s", path, exc)
        return
    results = raw.get("results") if isinstance(raw, dict) else raw
    if not isinstance(results, list) or not all(isinstance(entry, dict) for entry in results):
        _LOG.warning("unexpected freshness results shape at %s (%s)", path, type(raw).__name__)
        return
    errors = [entry for entry in results if _status(entry) == "error"]
    warns = [entry for entry in results if _status(entry) == "warn"]
    if errors:
        raise RuntimeError(f"freshness error-level results: {_result_names(errors)}")
    if warns:
        alerts.notify_warning(job_name, run_id, f"freshness warning: {_result_names(warns)}")


def _freshness_report_callable(job_name: str, freshness_path: str) -> Callable[..., None]:
    def _report(**context) -> None:
        report_freshness_results(freshness_path, job_name, context["run_id"])

    return _report


# Chain-outcome task states: the run did not succeed when any step reached
# one of these (Airflow vocabulary; the snapshot's own state excluded).
CHAIN_FAILURE_STATES = frozenset({"failed", "upstream_failed"})


def failed_chain_tasks(task_instances: Iterable[Any], exclude: str) -> list[str]:
    """Sorted step ids whose state failed the run, excluding ``exclude``.

    Pure — ``task_instances`` need only expose ``task_id``/``state``, so the
    rule is unit-testable without Airflow.
    """
    return sorted(
        str(ti.task_id)
        for ti in task_instances
        if str(ti.task_id) != exclude and str(ti.state) in CHAIN_FAILURE_STATES
    )