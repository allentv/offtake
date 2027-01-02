"""Airflow adapter: REST API operations + pure spec→DAG rendering (M1, design D1–D6).

``AirflowAdapter`` implements :class:`offtake.orchestrators.OrchestratorAdapter`
against the Airflow 2 REST API with stdlib ``urllib`` (no new deps); auth and
endpoint env are read per call. The render functions turn a validated
:class:`~offtake.jobspec.Job` into a plain :class:`DagDefinition` — plain data,
importable and unit-testable without Airflow installed. Only :func:`build_dag`
imports Airflow, lazily.

Command forms: build and freshness run ``dbt`` directly with the job's own
arguments (``Job.dbt_args()``) because ``offtake ci build`` applies CI
semantics of its own — a ``state:modified+`` default and unconditional
state-defer — and exposes no ``--defer`` passthrough, so it cannot express a
job's configured arguments faithfully; changing the CLI contract was off the
table (additive-only, design notes). ``docs_refresh`` runs through the CLI
(``offtake docs build``), which has a subcommand for exactly that. Per design
D2 all of it executes inside the Airflow container, which ships dbt-oss +
the offtake package.

Implementation split (every name below stays importable from this module):
- ``offtake.orchestrators.airflow_api`` — REST client, run history, adapter.
- ``offtake.orchestrators.airflow_commands`` — dbt/CLI commands, prod state.
- ``offtake.orchestrators.airflow_tasks`` — freshness report, chain outcome.
The gate/snapshot callables and the render/build layer live here so the
module-global redirections tests rely on (``snapshot_run``)
keep working.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from offtake import alerts, approvals, artifacts
from offtake.cli import PROFILES_DIR_ENV
from offtake.jobspec import Job
from offtake.snapshot import snapshot_run

from .airflow_api import (
    _HTTP_TIMEOUT_SECONDS,
    _JOB_FIELDS,
    _STATE_MAP,
    AIRFLOW_BASE_URL_DEFAULT,
    AIRFLOW_BASE_URL_ENV,
    API_PASSWORD_ENV,
    API_USER_DEFAULT,
    API_USER_ENV,
    JOB_RETRIES_DEFAULT,
    JOB_RETRIES_ENV,
    RUNS_LOOKUP_LIMIT,
    RUNS_PAGE_LIMIT,
    AirflowAdapter,
    _api_request,
    fetch_step_log,
    find_run,
    list_run_steps,
    list_runs,
    new_run_id,
)
from .airflow_commands import (
    _apply_command,
    _apply_state_dir,
    _build_command,
    _docs_command,
    _fetch_prod_state_callable,
    _freshness_command,
    _publish_prod_state_callable,
    _selection_record_command,
    _usable_state_dir,
    fetch_prod_state,
    publish_prod_state,
)
from .airflow_tasks import (
    CHAIN_FAILURE_STATES,
    _freshness_report_callable,
    _result_names,
    _status,
    failed_chain_tasks,
    report_freshness_results,
)

__all__ = [
    "AIRFLOW_BASE_URL_DEFAULT",
    "AIRFLOW_BASE_URL_ENV",
    "API_PASSWORD_ENV",
    "API_USER_DEFAULT",
    "API_USER_ENV",
    "APPLY_POOL_ENV",
    "APPLY_POOL_NAME",
    "APPLY_POOL_SLOTS_DEFAULT",
    "APPROVAL_GATE_TASK",
    "APPROVAL_POKE_INTERVAL_S",
    "APPROVAL_REQUEST_TASK",
    "APPROVAL_SENSOR_MODE",
    "CHAIN_FAILURE_STATES",
    "DAG_START_DATE",
    "JOB_RETRIES_DEFAULT",
    "JOB_RETRIES_ENV",
    "PROD_STATE_FETCH_TASK",
    "PROD_STATE_PUBLISH_TASK",
    "RUNS_LOOKUP_LIMIT",
    "RUNS_PAGE_LIMIT",
    "RUN_SNAPSHOT_TASK",
    "_HTTP_TIMEOUT_SECONDS",
    "_JOB_FIELDS",
    "_STATE_MAP",
    "AirflowAdapter",
    "DagDefinition",
    "TaskDefinition",
    "_api_request",
    "_apply_command",
    "_apply_state_dir",
    "_approval_gate_callable",
    "_approval_request_callable",
    "_build_command",
    "_docs_command",
    "_fetch_prod_state_callable",
    "_freshness_command",
    "_freshness_report_callable",
    "_publish_prod_state_callable",
    "_result_names",
    "_selection_record_command",
    "_snapshot_callable",
    "_status",
    "_usable_state_dir",
    "apply_pool_slots",
    "build_dag",
    "failed_chain_tasks",
    "fetch_prod_state",
    "fetch_step_log",
    "find_run",
    "list_run_steps",
    "list_runs",
    "new_run_id",
    "publish_prod_state",
    "render_dag",
    "report_freshness_results",
]

# Apply queue (design D3/D4): the single-slot pool serializing prod writes.
# Slot count is deployment-level (compose env), like OFFTAKE_JOB_RETRIES.
APPLY_POOL_NAME = "offtake_prod_apply"
APPLY_POOL_ENV = "OFFTAKE_APPLY_POOL_SLOTS"
APPLY_POOL_SLOTS_DEFAULT = 1
PROD_STATE_FETCH_TASK = "fetch_prod_state"
PROD_STATE_PUBLISH_TASK = "publish_prod_state"
# Run-finalization snapshot (design D4): appended to every DAG, runs on any
# outcome (trigger_rule all_done) so run detail always has data to show.
RUN_SNAPSHOT_TASK = "snapshot_run"

# Approval gate (add-prod-apply-approval D1, durable state D3):
# ``request_approval`` creates the record at run creation, then the sensor
# reads it each poke and ends — off pool, so neither a worker slot nor an
# apply-pool slot is held while a request waits; the gate only reads.
APPROVAL_GATE_TASK = "await_approval"
APPROVAL_REQUEST_TASK = "request_approval"
APPROVAL_POKE_INTERVAL_S = 60
APPROVAL_SENSOR_MODE = "reschedule"

# Static DAG start: runs schedule from "now" forward only, with catchup off
# (Airflow 2.10's core.catchup_by_default is True, so a nightly cron would
# otherwise backfill every interval missed since this date).
DAG_START_DATE = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class TaskDefinition:
    """One DAG task as plain data — exactly one of bash/python_callable."""

    task_id: str
    bash_command: str | None = None
    python_callable: Callable[..., bool | None] | None = None
    trigger_rule: str = "all_success"
    upstream: tuple[str, ...] = ()
    on_failure_callback: Callable[..., None] = alerts.failure_callback
    pool: str | None = None  # apply tasks only: the serialized prod-write slot
    priority_weight: int | None = None  # apply tasks only: pool slot order (see render_dag)
    retries: int | None = None  # None = inherit default_args; 0 = fail fast (see render_dag)
    # Approval gate (add-prod-apply-approval D1): a non-None sensor_mode
    # renders a PythonSensor in that mode (poke_interval between reads);
    # None renders the plain operator.
    sensor_mode: str | None = None
    poke_interval: int | None = None


@dataclass(frozen=True)
class DagDefinition:
    """One DAG as plain data: no Airflow types, fully unit-testable."""

    dag_id: str
    schedule: str | None  # None = manual-only
    default_args: dict
    tasks: tuple[TaskDefinition, ...]
    start_date: datetime  # Airflow requires it; render sets the static default
    catchup: bool = False  # never backfill: core.catchup_by_default is True
    pools: tuple[tuple[str, int], ...] = ()  # (name, slots) ensured at build


def apply_pool_slots() -> int:
    """Deployment-level apply-pool slot count (env, default 1 = serialized)."""
    return int(os.environ.get(APPLY_POOL_ENV, str(APPLY_POOL_SLOTS_DEFAULT)))


def _approval_request_callable(job_name: str, mount: Path | None = None) -> Callable[..., None]:
    """``request_approval`` task: create the run's pending record (durable state D3).

    Idempotent for API-triggered runs (pre-created); what makes the
    scheduler path's record exist before the gate's first read. Root
    resolves at task execution; ``mount`` is the test seam.
    """

    def _request(**context) -> None:
        target = artifacts.artifacts_root() if mount is None else mount
        approvals.create(str(context["run_id"]), job_name, approvals.SCHEDULER_REQUESTER, root=target)

    return _request


def _approval_gate_callable(job_name: str, mount: Path | str | None = None) -> Callable[..., bool]:
    """Sensor poke for ``await_approval`` (add-prod-apply-approval D1/D2).

    Reads only: ``request_approval`` created the record (durable state
    D3), so a poke can never overwrite a decision; the create below is
    only the fallback for a record-less pre-migration run. ``approved``
    passes; ``rejected`` fails immediately without retries
    (``AirflowFailException``: run snapshots failed, prod chain never
    runs); ``pending`` keeps waiting. Read errors raise and inherit
    default retries. Airflow imports lazily — importable without it.
    """

    def _gate(**context) -> bool:
        run_id = str(context["run_id"])
        target = artifacts.artifacts_root() if mount is None else mount  # resolved per poke
        record = approvals.read(run_id, root=target)
        if record is None:  # pre-migration run without a record: fallback create
            approvals.create(run_id, job_name, approvals.SCHEDULER_REQUESTER, root=target)
            return False
        status = record.get("status")
        if status == "approved":
            return True
        if status == "rejected":
            from airflow.exceptions import AirflowFailException  # pyrefly: ignore[missing-import]

            raise AirflowFailException(f"apply run {run_id!r} was rejected by {record.get('approver')}")
        return False

    return _gate


def _snapshot_callable(dag_id: str, project: str, freshness: bool) -> Callable[..., None]:
    def _snapshot(**context) -> None:
        snapshot_run(
            project,
            dag_id=dag_id,
            run_id=context["run_id"],
            freshness=freshness,
            # The store root, resolved at task execution (design D1): an
            # s3:// root uploads the snapshot beside the D7 keys.
            root=artifacts.artifacts_root(),
        )
        # Airflow 2.10 derives a run's terminal state from its leaf tasks
        # alone, and this all_done leaf always runs — so it must carry the
        # chain's outcome itself, or every failed run would report success
        # (orchestration spec: failed runs show ``failed`` in history).
        failed = failed_chain_tasks(context["dag_run"].get_task_instances(), RUN_SNAPSHOT_TASK)
        if failed:
            raise RuntimeError(f"run failed at step(s): {', '.join(failed)}")

    return _snapshot


def render_dag(job: Job, project_dir: str | Path) -> DagDefinition:
    """Render one job into a plain :class:`DagDefinition` — pure, no Airflow.

    Env is read at render time (i.e. at Airflow's DAG re-parse):
    ``OFFTAKE_JOB_RETRIES`` feeds ``default_args`` (design D6),
    ``OFFTAKE_ALERT_EMAIL`` wires Airflow-native failure email (design D4,
    via ``default_args['email']`` — ``email_on_failure`` defaults on),
    ``OFFTAKE_PROFILES_DIR`` mirrors the CLI's profiles resolution, and
    ``OFFTAKE_APPLY_POOL_SLOTS`` sizes the apply pool (design D4).

    Apply jobs (``apply: true``) render the serialized prod-write chain —
    fetch prod state → state-compare build → publish new prod manifest —
    with every task on the single-slot pool. Non-apply jobs render exactly
    as before, with no pool.

    Pool slot order is made explicit with priority weights (design D4's
    documented fallback — acceptance showed plain pool scheduling let the
    *next* run's fetch slip in before the current run's publish, so the
    second apply compared against a stale baseline): ``publish > build >
    fetch``, each with ``weight_rule: "absolute"`` so the weight is used as
    given (Airflow's default ``downstream`` rule would add the chain up and
    invert the order). A run's fetch can then only claim the slot after the
    previous run has published, which is what makes last-writer-wins hold.

    Approval gate (add-prod-apply-approval D1, durable state D3): a gated
    apply renders ``request_approval`` (record created for every trigger
    path) then one ``await_approval`` sensor ahead of ``fetch_prod_state``
    — off the pool, ``mode="reschedule"``, ~60 s pokes — so the prod chain
    cannot start until a decision releases it and the sensor only reads.
    Exempt and non-apply jobs render exactly as without the gate.
    """
    project = str(project_dir)
    profiles = os.environ.get(PROFILES_DIR_ENV) or project
    retries = int(os.environ.get(JOB_RETRIES_ENV, str(JOB_RETRIES_DEFAULT)))

    default_args: dict = {"owner": "offtake", "retries": retries}
    alert_email = os.environ.get(alerts.ALERT_EMAIL_ENV)
    if alert_email:  # compose sets "" when the .env var is absent: treat as unset
        default_args["email"] = [
            addr.strip() for addr in alert_email.split(",") if addr.strip()
        ]

    pool = APPLY_POOL_NAME if job.apply else None
    gated = job.apply and not job.approval_exempt
    if job.apply:
        fetch_weight, build_weight, publish_weight = 1, 2, 3
        tasks = [
            TaskDefinition(
                task_id=PROD_STATE_FETCH_TASK,
                python_callable=_fetch_prod_state_callable(project),
                # The gate is fetch's only extra upstream: everything below
                # (pool, weights, trigger rules) is untouched by the gate.
                upstream=(APPROVAL_GATE_TASK,) if gated else (),
                pool=pool,
                priority_weight=fetch_weight,
            ),
            TaskDefinition(
                task_id="build",
                bash_command=_apply_command(job, project, profiles),
                upstream=(PROD_STATE_FETCH_TASK,),
                pool=pool,
                priority_weight=build_weight,
            ),
            # all_success off the build: publish never runs after a failed
            # apply, so prod keeps its last-good manifest (design D3).
            TaskDefinition(
                task_id=PROD_STATE_PUBLISH_TASK,
                python_callable=_publish_prod_state_callable(project),
                trigger_rule="all_success",
                upstream=("build",),
                pool=pool,
                priority_weight=publish_weight,
            ),
        ]
        if gated:
            # Creation → gate → fetch, both head tasks pool-less: a
            # pending request holds no apply-pool or worker slot, and the
            # record exists before the first poke (durable state D3).
            tasks[0:0] = [
                TaskDefinition(
                    task_id=APPROVAL_REQUEST_TASK,
                    python_callable=_approval_request_callable(job.name),
                ),
                TaskDefinition(
                    task_id=APPROVAL_GATE_TASK,
                    python_callable=_approval_gate_callable(job.name),
                    sensor_mode=APPROVAL_SENSOR_MODE,
                    poke_interval=APPROVAL_POKE_INTERVAL_S,
                    upstream=(APPROVAL_REQUEST_TASK,),
                ),
            ]
    else:
        tasks = [
            TaskDefinition(task_id="build", bash_command=_build_command(job, project, profiles))
        ]
    if job.freshness:
        tasks.append(
            TaskDefinition(
                task_id="freshness",
                bash_command=_freshness_command(job, project, profiles),
                upstream=(tasks[-1].task_id,),
                pool=pool,
            )
        )
        report_path = str(Path(project) / "target" / "freshness.json")
        tasks.append(
            TaskDefinition(
                task_id="freshness_report",
                python_callable=_freshness_report_callable(job.name, report_path),
                upstream=("freshness",),
                pool=pool,
            )
        )
    if job.docs_refresh:
        # all_success + chained off the last task: never runs after a failed run.
        tasks.append(
            TaskDefinition(
                task_id="docs_refresh",
                bash_command=_docs_command(job, project),
                trigger_rule="all_success",
                upstream=(tasks[-1].task_id,),
                pool=pool,
            )
        )
    # Finalization snapshot (design D4): all_done fires after the chain
    # finishes — success, failure, or skip alike — and never on the apply
    # pool, so it cannot hold the prod-write slot.
    tasks.append(
        TaskDefinition(
            task_id=RUN_SNAPSHOT_TASK,
            python_callable=_snapshot_callable(job.name, project, job.freshness),
            trigger_rule="all_done",
            upstream=(tasks[-1].task_id,),
            # Failure propagation, not transient work: raise on the first
            # attempt instead of stalling the run's failed state behind a
            # full retry backoff.
            retries=0,
        )
    )
    return DagDefinition(
        dag_id=job.name,
        schedule=job.schedule,
        default_args=default_args,
        tasks=tuple(tasks),
        start_date=DAG_START_DATE,
        catchup=False,
        pools=((APPLY_POOL_NAME, apply_pool_slots()),) if job.apply else (),
    )


def build_dag(definition: DagDefinition):
    """Materialize a :class:`DagDefinition` into an Airflow ``DAG``.

    The only place Airflow is imported — everything else in this module stays
    importable and testable without it. Render-declared pools are created or
    updated here (DAG re-parse), so the slot count follows the deployment env.
    """
    from airflow.models import Pool  # pyrefly: ignore[missing-import]
    from airflow.operators.bash import BashOperator  # pyrefly: ignore[missing-import]
    from airflow.operators.python import PythonOperator  # pyrefly: ignore[missing-import]
    from airflow.sensors.python import PythonSensor  # pyrefly: ignore[missing-import]

    from airflow import DAG  # pyrefly: ignore[missing-import]

    for name, slots in definition.pools:
        Pool.create_or_update_pool(
            name, slots, "Offtake prod apply — serialized prod writes", False
        )

    dag = DAG(
        dag_id=definition.dag_id,
        schedule=definition.schedule,
        start_date=definition.start_date,
        catchup=definition.catchup,
        default_args=definition.default_args,
    )
    with dag:
        operators = {}  # task_id -> operator
        for task in definition.tasks:
            # Apply tasks pin an absolute pool priority (publish > build >
            # fetch); everything else keeps Airflow's defaults untouched.
            overrides: dict = {}
            if task.priority_weight is not None:
                overrides = {"priority_weight": task.priority_weight, "weight_rule": "absolute"}
            if task.retries is not None:
                overrides["retries"] = task.retries
            if task.sensor_mode is not None:
                # Approval gate (add-prod-apply-approval D1): reschedule
                # mode — each poke reads the record and ends, so no worker
                # or pool slot is held between pokes.
                operator = PythonSensor(
                    task_id=task.task_id,
                    python_callable=task.python_callable,
                    mode=task.sensor_mode,
                    poke_interval=(
                        task.poke_interval
                        if task.poke_interval is not None
                        else APPROVAL_POKE_INTERVAL_S
                    ),
                    trigger_rule=task.trigger_rule,
                    on_failure_callback=task.on_failure_callback,
                    **overrides,
                )
            elif task.bash_command is not None:
                operator = BashOperator(
                    task_id=task.task_id,
                    bash_command=task.bash_command,
                    trigger_rule=task.trigger_rule,
                    on_failure_callback=task.on_failure_callback,
                    pool=task.pool,
                    **overrides,
                )
            else:
                operator = PythonOperator(
                    task_id=task.task_id,
                    python_callable=task.python_callable,
                    trigger_rule=task.trigger_rule,
                    on_failure_callback=task.on_failure_callback,
                    pool=task.pool,
                    **overrides,
                )
            operators[task.task_id] = operator
        for task in definition.tasks:
            for upstream_id in task.upstream:
                operators[upstream_id] >> operators[task.task_id]
    return dag