"""History chip overlay for approval state (add-prod-apply-approval task 5.1, design D3).

``run_payload`` keeps the orchestrator's honest ``state`` and resolves the
display chip in one place: rejected → Cancelled, pending while queued or
running → Pending approval, everything else through ``chip_for_state``.
Split from ``test_webapi_approvals.py`` to stay under the file budget.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from offtake import approvals, webapi
from offtake.webapi import route_request


def _record(mount: Path, run_id: str = "ship__r1", requester: str = "alice") -> dict:
    return approvals.create(run_id, "ship", requester, mount=mount)


# --- task 5.1: history chip overlay (design D3) ------------------------------


def _history_run(run_id: str, state: str, job: str = "ship") -> dict:
    return {"dag_run_id": run_id, "dag_id": job, "state": state, "run_type": "manual"}


def test_pending_apply_in_run_history_reads_pending_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, "ship__r1")
    monkeypatch.setattr(webapi.runs, "list_runs", lambda job=None, limit=None: [
        _history_run("ship__r1", "running")
    ])

    status, payload = route_request("GET", "/api/runs", mount=tmp_path)

    assert status == 200
    [run] = payload["runs"]
    assert run["status"] == "Pending approval"
    assert run["approval"] == "pending"
    assert run["state"] == "running"  # the orchestrator's honest report stays


def test_rejected_apply_reads_cancelled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, "ship__r1")
    approvals.decide("ship__r1", "rejected", "admin", reason="no", mount=tmp_path)
    monkeypatch.setattr(webapi.runs, "list_runs", lambda job=None, limit=None: [
        _history_run("ship__r1", "failed")  # gate failed the run
    ])

    status, payload = route_request("GET", "/api/runs", mount=tmp_path)

    assert status == 200
    [run] = payload["runs"]
    assert run["status"] == "Cancelled"
    assert run["approval"] == "rejected"


def test_pending_record_on_a_failed_run_reads_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Run died while the request pended: history shows the honest failure,
    # never a stale Pending approval.
    _record(tmp_path, "ship__r1")
    monkeypatch.setattr(webapi.runs, "list_runs", lambda job=None, limit=None: [
        _history_run("ship__r1", "failed")
    ])

    status, payload = route_request("GET", "/api/runs", mount=tmp_path)

    assert status == 200
    [run] = payload["runs"]
    assert run["status"] == "Error"
    assert run["approval"] == "pending"


def test_non_apply_runs_are_unaffected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(webapi.runs, "list_runs", lambda job=None, limit=None: [
        _history_run("nightly__20261231T030000000000", "success", job="nightly"),
        _history_run("nightly__20261231T040000000000", "failed", job="nightly"),
    ])

    status, payload = route_request("GET", "/api/runs", mount=tmp_path)

    assert status == 200
    assert [(r["status"], r["approval"]) for r in payload["runs"]] == [
        ("Success", None),
        ("Error", None),
    ]


def test_run_detail_carries_the_approval_overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record(tmp_path, "ship__r1")
    monkeypatch.setattr(
        webapi.runs, "find_run", lambda run_id, *a, **k: _history_run(run_id, "queued")
    )
    monkeypatch.setattr(webapi.runs, "list_run_steps", lambda dag_id, run_id: [])

    status, payload = route_request("GET", "/api/runs/ship__r1", mount=tmp_path)

    assert status == 200
    assert payload["run"]["approval"] == "pending"
    assert payload["run"]["status"] == "Pending approval"
