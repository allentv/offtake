"""Approval gate render + poke tests (add-prod-apply-approval tasks 3.1–3.3).

No Airflow install: ``render_dag`` produces plain data, and the rejected
branch's lazy ``AirflowFailException`` import resolves against a stub
module injected into ``sys.modules``.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from offtake import approvals
from offtake.jobspec import Job
from offtake.orchestrators.airflow import (
    APPLY_POOL_NAME,
    APPROVAL_GATE_TASK,
    PROD_STATE_FETCH_TASK,
    PROD_STATE_PUBLISH_TASK,
    RUN_SNAPSHOT_TASK,
    _approval_gate_callable,
    failed_chain_tasks,
    render_dag,
)


def _apply_job(**overrides) -> Job:
    return Job(name="ship", target="prod", apply=True, **overrides)


def _gate_of(job: Job, project="/workspace/project"):
    """Rendered task map plus the gate's poke (None when the job is ungated)."""
    definition = render_dag(job, project)
    tasks = {task.task_id: task for task in definition.tasks}
    gate = tasks.get(APPROVAL_GATE_TASK)
    return tasks, (gate.python_callable if gate is not None else None)


# --- task 3.1: render -------------------------------------------------------


def test_gated_apply_renders_sensor_upstream_of_fetch_off_the_pool():
    tasks, _ = _gate_of(_apply_job())
    gate = tasks[APPROVAL_GATE_TASK]
    assert gate.sensor_mode == "reschedule"
    assert gate.poke_interval == 60
    assert gate.pool is None  # holds no apply-pool slot while waiting
    assert gate.priority_weight is None
    assert gate.upstream == ()  # root: nothing waits on the gate but fetch
    assert tasks[PROD_STATE_FETCH_TASK].upstream == (APPROVAL_GATE_TASK,)


def test_gate_leaves_chain_pool_weights_and_trigger_rules_untouched():
    tasks, _ = _gate_of(_apply_job(freshness=True, docs_refresh=True))
    for tid in (PROD_STATE_FETCH_TASK, "build", PROD_STATE_PUBLISH_TASK):
        assert tasks[tid].pool == APPLY_POOL_NAME
    assert [tasks[t].priority_weight for t in (PROD_STATE_FETCH_TASK, "build", PROD_STATE_PUBLISH_TASK)] == [1, 2, 3]
    assert tasks[PROD_STATE_PUBLISH_TASK].trigger_rule == "all_success"  # success-only publish
    assert tasks[RUN_SNAPSHOT_TASK].trigger_rule == "all_done"
    assert tasks[PROD_STATE_PUBLISH_TASK].upstream == ("build",)


def test_approval_exempt_apply_renders_exactly_as_without_the_gate():
    tasks, _ = _gate_of(_apply_job(approval_exempt=True))
    assert APPROVAL_GATE_TASK not in tasks
    assert tasks[PROD_STATE_FETCH_TASK].upstream == ()
    assert list(tasks) == [PROD_STATE_FETCH_TASK, "build", PROD_STATE_PUBLISH_TASK, RUN_SNAPSHOT_TASK]


def test_non_apply_job_renders_no_sensor():
    definition = render_dag(Job(name="nightly", schedule="0 3 * * *"), "p")
    assert APPROVAL_GATE_TASK not in {t.task_id for t in definition.tasks}


# --- task 3.2: poke logic ---------------------------------------------------


@pytest.fixture()
def record_mount(tmp_path: Path) -> Path:
    return tmp_path


def test_first_poke_creates_the_scheduler_record_and_waits(record_mount: Path):
    gate = _approval_gate_callable("ship", mount=record_mount)
    assert gate(run_id="ship__r1") is False
    record = approvals.read("ship__r1", mount=record_mount)
    assert record is not None
    assert record["requester"] == approvals.SCHEDULER_REQUESTER
    assert record["status"] == "pending"


def test_pending_record_keeps_waiting(record_mount: Path):
    approvals.create("ship__r1", "ship", "alice", mount=record_mount)
    gate = _approval_gate_callable("ship", mount=record_mount)
    assert gate(run_id="ship__r1") is False
    record = approvals.read("ship__r1", mount=record_mount)
    assert record is not None and record["status"] == "pending"


def test_approved_record_passes(record_mount: Path):
    approvals.create("ship__r1", "ship", "alice", mount=record_mount)
    approvals.decide("ship__r1", "approved", "admin", mount=record_mount)
    gate = _approval_gate_callable("ship", mount=record_mount)
    assert gate(run_id="ship__r1") is True


def test_rejected_record_fails_immediately_without_retries(
    record_mount: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No Airflow in the dev venv: resolve the lazy import against a stub.
    class AirflowFailException(Exception):
        pass

    exc_mod = types.ModuleType("airflow.exceptions")
    exc_mod.AirflowFailException = AirflowFailException  # pyrefly: ignore[missing-attribute]
    airflow_mod = types.ModuleType("airflow")
    monkeypatch.setitem(sys.modules, "airflow", airflow_mod)
    monkeypatch.setitem(sys.modules, "airflow.exceptions", exc_mod)

    approvals.create("ship__r1", "ship", "alice", mount=record_mount)
    approvals.decide("ship__r1", "rejected", "admin", reason="no", mount=record_mount)
    gate = _approval_gate_callable("ship", mount=record_mount)
    with pytest.raises(AirflowFailException, match="rejected"):
        gate(run_id="ship__r1")
    # The record stays rejected — a fail exception, not a wait.
    record = approvals.read("ship__r1", mount=record_mount)
    assert record is not None and record["status"] == "rejected"


def test_gate_failure_propagates_through_failed_chain_tasks():
    # Rejected gate → the gate itself failed, fetch/build upstream_failed,
    # publish skipped (its all_success is unmet), snapshot all_done still
    # runs: the chain reports failed without publish ever touching prod.
    class TI:
        def __init__(self, task_id, state):
            self.task_id = task_id
            self.state = state

    instances = [
        TI(APPROVAL_GATE_TASK, "failed"),
        TI(PROD_STATE_FETCH_TASK, "upstream_failed"),
        TI("build", "upstream_failed"),
        TI(PROD_STATE_PUBLISH_TASK, "skipped"),
        TI(RUN_SNAPSHOT_TASK, "success"),
    ]
    failed = failed_chain_tasks(instances, exclude=RUN_SNAPSHOT_TASK)
    assert failed == sorted([APPROVAL_GATE_TASK, PROD_STATE_FETCH_TASK, "build"])
    assert PROD_STATE_PUBLISH_TASK not in failed  # skipped, never ran
    assert failed  # non-empty → the snapshot task raises: run = failed


# --- task 3.3: composed behavior, offline ----------------------------------


def test_pending_gate_holds_fetch_and_approval_releases_it(
    record_mount: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("offtake.orchestrators.airflow.ARTIFACTS_MOUNT", record_mount)
    tasks, gate = _gate_of(_apply_job())
    assert gate is not None
    fetch_upstream = tasks[PROD_STATE_FETCH_TASK].upstream
    assert fetch_upstream == (APPROVAL_GATE_TASK,)

    # Pending record: the gate does not pass, so fetch — all_success off
    # the gate — cannot become ready while the request sits undecided.
    approvals.create("ship__r1", "ship", "alice", mount=record_mount)
    assert gate(run_id="ship__r1") is False

    # Approve: the same rendered gate now passes, and the gate is fetch's
    # only upstream — the run enters the apply-pool queue.
    approvals.decide("ship__r1", "approved", "admin", mount=record_mount)
    gate_passed = gate(run_id="ship__r1")
    assert gate_passed is True
    # The gate is fetch's only upstream, so fetch's all_success is now met.
    assert fetch_upstream == (APPROVAL_GATE_TASK,) and gate_passed
