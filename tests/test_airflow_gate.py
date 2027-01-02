"""Approval gate render + poke tests (add-prod-apply-approval tasks 3.1–3.3).

No Airflow install: ``render_dag`` produces plain data, and the rejected
branch's lazy ``AirflowFailException`` import resolves against a stub
module injected into ``sys.modules``. Durable-state task 2.2 adds the
``request_approval`` creation task ahead of the sensor and the
cross-handle visibility check (two handles, one root).
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from offtake import approvals, artifacts
from offtake.jobspec import Job
from offtake.orchestrators.airflow import (
    APPLY_POOL_NAME,
    APPROVAL_GATE_TASK,
    APPROVAL_REQUEST_TASK,
    PROD_STATE_FETCH_TASK,
    PROD_STATE_PUBLISH_TASK,
    RUN_SNAPSHOT_TASK,
    _approval_gate_callable,
    _approval_request_callable,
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


def test_gated_apply_renders_creation_then_sensor_then_fetch():
    tasks, _ = _gate_of(_apply_job())
    request = tasks[APPROVAL_REQUEST_TASK]
    assert request.upstream == ()  # root: the record is created first
    assert request.sensor_mode is None
    assert request.pool is None
    assert request.python_callable is not None
    gate = tasks[APPROVAL_GATE_TASK]
    assert gate.sensor_mode == "reschedule"
    assert gate.poke_interval == 60
    assert gate.pool is None  # holds no apply-pool slot while waiting
    assert gate.priority_weight is None
    assert gate.upstream == (APPROVAL_REQUEST_TASK,)  # reads only after creation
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
    assert APPROVAL_REQUEST_TASK not in tasks
    assert tasks[PROD_STATE_FETCH_TASK].upstream == ()
    assert list(tasks) == [PROD_STATE_FETCH_TASK, "build", PROD_STATE_PUBLISH_TASK, RUN_SNAPSHOT_TASK]


def test_non_apply_job_renders_no_sensor():
    definition = render_dag(Job(name="nightly", schedule="0 3 * * *"), "p")
    assert APPROVAL_GATE_TASK not in {t.task_id for t in definition.tasks}
    assert APPROVAL_REQUEST_TASK not in {t.task_id for t in definition.tasks}


# --- tasks 2.2/3.2: creation, then read-only pokes ---------------------------


@pytest.fixture
def record_mount(tmp_path: Path) -> Path:
    return tmp_path


def test_request_task_creates_the_scheduler_record_for_the_gate(record_mount: Path):
    # The DAG's creation task is what makes a scheduler run's record exist
    # before the sensor's first read (durable state D3).
    request = _approval_request_callable("ship", mount=record_mount)
    request(run_id="ship__r1")
    record = approvals.read("ship__r1", root=record_mount)
    assert record is not None
    assert record["requester"] == approvals.SCHEDULER_REQUESTER
    assert record["status"] == "pending"
    assert record["job"] == "ship"


def test_gate_only_reads_when_the_record_exists(
    record_mount: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _approval_request_callable("ship", mount=record_mount)
    request(run_id="ship__r1")

    def _must_not_create(*args, **kwargs):  # pragma: no cover - assertion tripwire
        raise AssertionError("the gate must not create when the record exists")

    monkeypatch.setattr(approvals, "create", _must_not_create)
    gate = _approval_gate_callable("ship", mount=record_mount)
    assert gate(run_id="ship__r1") is False  # pending, read through — no write
    approvals.decide("ship__r1", "approved", "admin", root=record_mount)
    assert gate(run_id="ship__r1") is True  # approved, still only read


def test_fallback_first_poke_creates_the_scheduler_record_and_waits(record_mount: Path):
    # Pre-migration fallback only: no creation task ran (record absent).
    gate = _approval_gate_callable("ship", mount=record_mount)
    assert gate(run_id="ship__r1") is False
    record = approvals.read("ship__r1", root=record_mount)
    assert record is not None
    assert record["requester"] == approvals.SCHEDULER_REQUESTER
    assert record["status"] == "pending"


def test_pending_record_keeps_waiting(record_mount: Path):
    approvals.create("ship__r1", "ship", "alice", root=record_mount)
    gate = _approval_gate_callable("ship", mount=record_mount)
    assert gate(run_id="ship__r1") is False
    record = approvals.read("ship__r1", root=record_mount)
    assert record is not None
    assert record["status"] == "pending"


def test_approved_record_passes(record_mount: Path):
    approvals.create("ship__r1", "ship", "alice", root=record_mount)
    approvals.decide("ship__r1", "approved", "admin", root=record_mount)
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

    approvals.create("ship__r1", "ship", "alice", root=record_mount)
    approvals.decide("ship__r1", "rejected", "admin", reason="no", root=record_mount)
    gate = _approval_gate_callable("ship", mount=record_mount)
    with pytest.raises(AirflowFailException, match="rejected"):
        gate(run_id="ship__r1")
    # The record stays rejected — a fail exception, not a wait.
    record = approvals.read("ship__r1", root=record_mount)
    assert record is not None
    assert record["status"] == "rejected"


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
    # The rendered gate resolves its default root at poke time from the env.
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(record_mount))
    tasks, gate = _gate_of(_apply_job())
    assert gate is not None
    fetch_upstream = tasks[PROD_STATE_FETCH_TASK].upstream
    assert fetch_upstream == (APPROVAL_GATE_TASK,)

    # Pending record: the gate does not pass, so fetch — all_success off
    # the gate — cannot become ready while the request sits undecided.
    approvals.create("ship__r1", "ship", "alice", root=record_mount)
    assert gate(run_id="ship__r1") is False

    # Approve: the same rendered gate now passes, and the gate is fetch's
    # only upstream — the run enters the apply-pool queue.
    approvals.decide("ship__r1", "approved", "admin", root=record_mount)
    gate_passed = gate(run_id="ship__r1")
    assert gate_passed is True
    # The gate is fetch's only upstream, so fetch's all_success is now met.
    assert fetch_upstream == (APPROVAL_GATE_TASK,)
    assert gate_passed
    assert tasks[APPROVAL_REQUEST_TASK].upstream == ()  # creation stays the root


@pytest.mark.parametrize("backend", ["filesystem", "s3"])
def test_decision_reaches_the_gate_through_a_different_handle_on_one_root(
    backend: str, tmp_path: Path, fake_s3
) -> None:
    # durable-state task 2.2: one process records the decision through one
    # approvals handle; the gate reads it back through another handle on
    # the same root — no shared volume, no restart between them.
    if backend == "s3":
        writer: str = "s3://state-bucket/prod-apply"
        reader: Path | str = writer
    else:
        writer = str(tmp_path / "store")
        reader = tmp_path / "store"
    approvals.create("ship__r1", "ship", "alice", root=writer)
    approvals.decide("ship__r1", "approved", "admin", root=writer)

    gate = _approval_gate_callable("ship", mount=reader)
    assert gate(run_id="ship__r1") is True
