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
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shlex
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from offtake import alerts, artifacts
from offtake.cli import PROFILES_DIR_ENV, STATE_DIR_ENV, _project_identity
from offtake.jobspec import SPEC_VERSION, Job, JobSpec, JobSpecError, parse_job_spec

_LOG = logging.getLogger(__name__)

AIRFLOW_BASE_URL_ENV = "AIRFLOW_BASE_URL"
AIRFLOW_BASE_URL_DEFAULT = "http://localhost:8080/airflow"
API_USER_ENV = "OFFTAKE_AIRFLOW_API_USER"
API_USER_DEFAULT = "offtake"
API_PASSWORD_ENV = "OFFTAKE_AIRFLOW_API_PASSWORD"
JOB_RETRIES_ENV = "OFFTAKE_JOB_RETRIES"
JOB_RETRIES_DEFAULT = 1

# Static DAG start: runs schedule from "now" forward only, with catchup off
# (Airflow 2.10's core.catchup_by_default is True, so a nightly cron would
# otherwise backfill every interval missed since this date).
DAG_START_DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)

_HTTP_TIMEOUT_SECONDS = 10

# Airflow DagRun states → the OrchestratorAdapter status contract.
_STATE_MAP = {
    "queued": "queued",
    "running": "running",
    "success": "success",
    "failed": "failed",
}

_JOB_FIELDS = (
    "name",
    "schedule",
    "select",
    "target",
    "full_refresh",
    "defer",
    "freshness",
    "docs_refresh",
)


def _api_request(method: str, path: str, body: dict | None = None) -> dict:
    """One authenticated call against ``{AIRFLOW_BASE_URL}/api/v1``.

    Env is read at call time (not import time) so callers and tests control
    the endpoint and credentials.
    """
    base = os.environ.get(AIRFLOW_BASE_URL_ENV, AIRFLOW_BASE_URL_DEFAULT).rstrip("/")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{base}/api/v1{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    credentials = (
        f"{os.environ.get(API_USER_ENV, API_USER_DEFAULT)}:"
        f"{os.environ.get(API_PASSWORD_ENV, '')}"
    )
    token = base64.b64encode(credentials.encode()).decode()
    request.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS) as response:
        return json.loads(response.read())


class AirflowAdapter:
    """``OrchestratorAdapter`` implementation over the Airflow REST API.

    Triggered runs get a generated ``dag_run_id`` of the form
    ``<job>__<timestamp>``: Airflow has no run-by-id endpoint, so the job name
    embedded in the run id is what lets :meth:`status` find the run. Status of
    run ids this adapter never issued (e.g. ``scheduled__…``) is not
    resolvable through the API and is out of contract.
    """

    def validate(self, spec: JobSpec) -> list[str]:
        """Return every problem found; empty means the spec is deployable.

        Structural checks delegate to ``jobspec.parse_job_spec`` — each job is
        validated on its own so one bad job cannot hide the next, and
        cross-job duplicate names are reported explicitly with the name (the
        parser raises at the first error, so it can never report both).
        """
        problems: list[str] = []
        if spec.version != SPEC_VERSION:
            problems.append(
                f"unsupported job spec version: {spec.version!r} (expected {SPEC_VERSION})"
            )
        project_ok = isinstance(spec.project, str) and bool(spec.project.strip())
        if not project_ok:
            problems.append("'project' is required and must be a non-empty string")
        if not spec.jobs:
            problems.append("'jobs' must be a non-empty list")
            return problems
        # Stand-in so a broken project doesn't repeat on every per-job check.
        project = spec.project if project_ok else "project"
        seen: set[str] = set()
        for i, job in enumerate(spec.jobs):
            if not isinstance(job, Job):
                problems.append(f"jobs[{i}]: not a job definition: {job!r}")
                continue
            raw = {field: getattr(job, field) for field in _JOB_FIELDS}
            try:
                parse_job_spec({"version": SPEC_VERSION, "project": project, "jobs": [raw]})
            except JobSpecError as exc:
                problems.append(str(exc))
            if isinstance(job.name, str):
                if job.name in seen:
                    problems.append(f"duplicate job name: {job.name!r}")
                seen.add(job.name)
        return problems

    def deploy(self, project: Path, spec: JobSpec) -> None:
        """Validate and reconcile — this writes no files (design D1).

        Airflow discovers DAGs from the mounted spec at its next re-parse, so
        deploy changes no orchestrator state itself: an invalid spec raises
        here, before any re-parse could pick it up, and a valid one reconciles
        added/removed jobs on the next parse.
        """
        problems = self.validate(spec)
        if problems:
            raise JobSpecError("\n".join(problems))
        _LOG.info(
            "validated %d job(s) from %s — schedules reconcile at Airflow's "
            "next DAG re-parse: %s",
            len(spec.jobs),
            project,
            ", ".join(job.name for job in spec.jobs),
        )

    def trigger(self, job_name: str, overrides: dict | None = None) -> str:
        """Start a run of ``job_name``; return its run id (usable with status).

        ``overrides`` becomes the run's ``conf`` (readable from task context).
        """
        run_id = f"{job_name}__{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}"
        response = _api_request(
            "POST",
            f"/dags/{quote(job_name, safe='')}/dagRuns",
            {"dag_run_id": run_id, "conf": overrides or {}},
        )
        return response["dag_run_id"]

    def status(self, run_id: str) -> str:
        """Return one of: queued | running | success | failed."""
        if "__" not in run_id:
            raise ValueError(
                f"run id {run_id!r} does not embed a job name; "
                "pass a run id returned by trigger()"
            )
        dag_id = run_id.rsplit("__", 1)[0]
        response = _api_request(
            "GET",
            f"/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}",
        )
        return _STATE_MAP[response["state"]]


@dataclass(frozen=True)
class TaskDefinition:
    """One DAG task as plain data — exactly one of bash/python_callable."""

    task_id: str
    bash_command: str | None = None
    python_callable: Callable[..., None] | None = None
    trigger_rule: str = "all_success"
    upstream: tuple[str, ...] = ()
    on_failure_callback: Callable[..., None] = alerts.failure_callback


@dataclass(frozen=True)
class DagDefinition:
    """One DAG as plain data: no Airflow types, fully unit-testable."""

    dag_id: str
    schedule: str | None  # None = manual-only
    default_args: dict
    tasks: tuple[TaskDefinition, ...]
    start_date: datetime  # Airflow requires it; render sets the static default
    catchup: bool = False  # never backfill: core.catchup_by_default is True


def _usable_state_dir(project: Path) -> Path | None:
    """Local prod-state dir holding ``manifest.json`` for ``--defer``, or None.

    dbt reads ``--state`` from the filesystem only, so an s3:// artifacts root
    or a not-yet-pushed manifest degrades to a non-deferred build with a
    warning — the same graceful degradation ``offtake ci build`` applies for
    CI (MVP-SCOPE §8.5).
    """
    override = os.environ.get(STATE_DIR_ENV)
    if override:
        candidate = Path(override)
    else:
        candidate = Path(artifacts.artifacts_root()) / _project_identity(project) / "prod"
    return candidate if (candidate / "manifest.json").is_file() else None


def _build_command(job: Job, project: str, profiles: str) -> str:
    """``dbt build`` carrying exactly the job's configured arguments."""
    args = ["dbt", "build", "--project-dir", project, "--profiles-dir", profiles]
    args += job.dbt_args()
    if job.defer:
        # job-spec contract: the adapter must also pass --state (docs/job-spec.md).
        state = _usable_state_dir(Path(project))
        if state is None:
            _LOG.warning(
                "job %r: defer requested but no local prod manifest found; "
                "building without --defer",
                job.name,
            )
            args.remove("--defer")
        else:
            pos = args.index("--defer") + 1
            args[pos:pos] = ["--state", str(state)]
    return shlex.join(args)


def _freshness_command(job: Job, project: str, profiles: str) -> str:
    """``dbt freshness`` over all configured sources, against the job's target.

    No selection passthrough: freshness config lives on the sources, not on
    the job's model selection, and error-level breaches make dbt exit
    non-zero — that failure *is* the freshness task failing (design D5).
    """
    return shlex.join(
        [
            "dbt",
            "freshness",
            "--project-dir",
            project,
            "--profiles-dir",
            profiles,
            "--target",
            job.target,
        ]
    )


def _docs_command(job: Job, project: str) -> str:
    """``offtake docs build`` — the CLI subcommand for docs (D2)."""
    return shlex.join(
        ["offtake", "docs", "build", "--project", project, "--target", job.target]
    )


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


def render_dag(job: Job, project_dir: str | Path) -> DagDefinition:
    """Render one job into a plain :class:`DagDefinition` — pure, no Airflow.

    Env is read at render time (i.e. at Airflow's DAG re-parse):
    ``OFFTAKE_JOB_RETRIES`` feeds ``default_args`` (design D6),
    ``OFFTAKE_ALERT_EMAIL`` wires Airflow-native failure email (design D4,
    via ``default_args['email']`` — ``email_on_failure`` defaults on), and
    ``OFFTAKE_PROFILES_DIR`` mirrors the CLI's profiles resolution.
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

    tasks = [
        TaskDefinition(task_id="build", bash_command=_build_command(job, project, profiles))
    ]
    if job.freshness:
        tasks.append(
            TaskDefinition(
                task_id="freshness",
                bash_command=_freshness_command(job, project, profiles),
                upstream=("build",),
            )
        )
        report_path = str(Path(project) / "target" / "freshness.json")
        tasks.append(
            TaskDefinition(
                task_id="freshness_report",
                python_callable=_freshness_report_callable(job.name, report_path),
                upstream=("freshness",),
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
            )
        )
    return DagDefinition(
        dag_id=job.name,
        schedule=job.schedule,
        default_args=default_args,
        tasks=tuple(tasks),
        start_date=DAG_START_DATE,
        catchup=False,
    )


def build_dag(definition: DagDefinition):
    """Materialize a :class:`DagDefinition` into an Airflow ``DAG``.

    The only place Airflow is imported — everything else in this module stays
    importable and testable without it.
    """
    from airflow import DAG  # pyrefly: ignore[missing-import]

    from airflow.operators.bash import BashOperator  # pyrefly: ignore[missing-import]
    from airflow.operators.python import PythonOperator  # pyrefly: ignore[missing-import]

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
            if task.bash_command is not None:
                operator = BashOperator(
                    task_id=task.task_id,
                    bash_command=task.bash_command,
                    trigger_rule=task.trigger_rule,
                    on_failure_callback=task.on_failure_callback,
                )
            else:
                operator = PythonOperator(
                    task_id=task.task_id,
                    python_callable=task.python_callable,
                    trigger_rule=task.trigger_rule,
                    on_failure_callback=task.on_failure_callback,
                )
            operators[task.task_id] = operator
        for task in definition.tasks:
            for upstream_id in task.upstream:
                operators[upstream_id] >> operators[task.task_id]
    return dag
