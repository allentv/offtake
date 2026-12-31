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
import shutil
import tempfile
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from offtake import alerts, approvals, artifacts
from offtake.cli import PROFILES_DIR_ENV, STATE_DIR_ENV, _project_identity
from offtake.jobspec import SPEC_VERSION, Job, JobSpec, JobSpecError, parse_job_spec
from offtake.snapshot import ARTIFACTS_MOUNT, snapshot_run

_LOG = logging.getLogger(__name__)

AIRFLOW_BASE_URL_ENV = "AIRFLOW_BASE_URL"
AIRFLOW_BASE_URL_DEFAULT = "http://localhost:8080/airflow"
API_USER_ENV = "OFFTAKE_AIRFLOW_API_USER"
API_USER_DEFAULT = "offtake"
API_PASSWORD_ENV = "OFFTAKE_AIRFLOW_API_PASSWORD"
JOB_RETRIES_ENV = "OFFTAKE_JOB_RETRIES"
JOB_RETRIES_DEFAULT = 1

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

# Approval gate (add-prod-apply-approval D1): sensor task upstream of the
# prod-write chain, off the pool. Each poke reads the approval record and
# ends, so no worker slot or pool slot is held while a request waits.
APPROVAL_GATE_TASK = "await_approval"
APPROVAL_POKE_INTERVAL_S = 60
APPROVAL_SENSOR_MODE = "reschedule"

# Static DAG start: runs schedule from "now" forward only, with catchup off
# (Airflow 2.10's core.catchup_by_default is True, so a nightly cron would
# otherwise backfill every interval missed since this date).
DAG_START_DATE = datetime(2026, 1, 1, tzinfo=UTC)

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
    "apply",
    "approval_exempt",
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


# UI-read run history (design D3): same env/auth as trigger/status, but a
# module-level concern — deliberately outside the OrchestratorAdapter
# protocol so the future Dagster adapter grows its own list_runs.
RUNS_PAGE_LIMIT = 100
RUNS_LOOKUP_LIMIT = 500  # detail lookup scans at most this many recent runs


def list_runs(job_name: str | None = None, limit: int = RUNS_PAGE_LIMIT) -> list[dict]:
    """Newest-first DAG runs, optionally scoped to one job (dag id).

    ``~`` is Airflow's documented wildcard dag id: runs across all DAGs.
    """
    scope = quote(job_name, safe="") if job_name is not None else "~"
    return _api_request("GET", f"/dags/{scope}/dagRuns?limit={limit}&order_by=-id")["dag_runs"]


def find_run(run_id: str, limit: int = RUNS_LOOKUP_LIMIT) -> dict | None:
    """Resolve one run by id from the retained history.

    Airflow has no run-by-id endpoint for an unknown DAG, and scheduled run
    ids (``scheduled__…``) don't embed one, so lookup scans the shared
    list; runs older than ``limit`` are outside the lookup window.
    """
    for run in list_runs(limit=limit):
        if run.get("dag_run_id") == run_id:
            return run
    return None


def list_run_steps(dag_id: str, run_id: str) -> list[dict]:
    """Per-step task instances for one run — the run-detail timeline (D3)."""
    path = f"/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}/taskInstances"
    return _api_request("GET", path)["task_instances"]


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

    def trigger(self, job_name: str, overrides: dict | None = None, run_id: str | None = None) -> str:
        """Start a run of ``job_name``; return its run id (usable with status).

        ``overrides`` becomes the run's ``conf`` (readable from task context).
        ``run_id`` pre-allocates the id (add-prod-apply-approval D2: the
        control plane allocates it first so an approval record can be
        persisted before the run exists); otherwise one is generated.
        """
        run_id = run_id or new_run_id(job_name)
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


def new_run_id(job_name: str) -> str:
    """The adapter's run-id form ``<job>__<timestamp>`` — callable by any
    producer that must know the id before triggering (add-prod-apply-approval D2)."""
    return f"{job_name}__{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}"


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


def _apply_state_dir(project: Path) -> Path:
    """Local dir the apply fetch step materializes the prod manifest into.

    dbt reads ``--state`` from the filesystem only; the dir is per-container
    temp space, and applies are serialized by the pool, so one process owns
    it at a time.
    """
    return Path(tempfile.gettempdir()) / "offtake-prod-state" / _project_identity(project)


def fetch_prod_state(project_dir: str, state_dir: Path) -> None:
    """Materialize the current prod manifest for an apply's ``--state`` (D3).

    Reads the D7 prod key from the artifact store (s3 or filesystem root).
    A missing manifest raises with an actionable message — an apply must
    never silently degrade to a full build.
    """
    root = artifacts.artifacts_root()
    project = _project_identity(Path(project_dir))
    if artifacts.is_s3_uri(root):
        source = artifacts.s3_artifact_prefix(root, project, "prod")
        try:
            found = artifacts.fetch_manifest(source, state_dir)
        except artifacts.ArtifactStoreError as e:
            raise RuntimeError(f"apply state unavailable: {e}") from e
    else:
        manifest = artifacts.artifact_dir(root, project, "prod") / "manifest.json"
        source = str(manifest)
        found = manifest.is_file()
        if found:
            state_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(manifest, state_dir / "manifest.json")
    if not found:
        raise RuntimeError(
            f"no prod manifest at {source} — seed the prod baseline first "
            "(full prod build, then `offtake artifacts push --env prod`), "
            "then re-trigger this apply"
        )


def publish_prod_state(project_dir: str) -> None:
    """Publish ``target/`` artifacts as the new ``<project>/prod`` baseline (D3).

    What makes last-writer-wins true: the next queued apply's state compare
    reads this. Rendered only on the success path (``trigger_rule:
    all_success``), so a failed apply keeps prod's last-good manifest.
    """
    root = artifacts.artifacts_root()
    project = _project_identity(Path(project_dir))
    for location in artifacts.store_run_artifacts(
        Path(project_dir) / "target", root, project, "prod"
    ):
        _LOG.info("published prod state: %s", location)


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


def _selection_record_command(project: str, profiles: str, state: Path, target: str) -> str:
    """``offtake selection record`` — persist the state diff for the blast radius.

    Chain separator is ``;`` on purpose: recording is best-effort (design
    D1), so its outcome must never gate the build chained after it — the
    build's own exit code stays the task's exit code either way.
    """
    record = shlex.join(
        [
            "offtake",
            "selection",
            "record",
            "--project",
            project,
            "--profiles-dir",
            profiles,
            "--state-dir",
            str(state),
            "--target",
            target,
        ]
    )
    return f"{record} ; "


def _build_command(job: Job, project: str, profiles: str) -> str:
    """``dbt build`` carrying exactly the job's configured arguments."""
    args = ["dbt", "build", "--write-catalog", "--project-dir", project, "--profiles-dir", profiles]
    args += job.dbt_args()
    record = ""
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
            # State-aware build: record the same state dir the build uses.
            record = _selection_record_command(project, profiles, state, job.target)
    return record + shlex.join(args)


def _apply_command(job: Job, project: str, profiles: str) -> str:
    """The apply build: only nodes changed vs the current prod manifest (D3).

    ``select`` is fixed at ``state:modified+`` for apply jobs
    (docs/job-spec.md); ``full_refresh`` passes through as job config.
    The ``--state`` dir is filled by the upstream ``fetch_prod_state`` task.
    """
    state = _apply_state_dir(Path(project))
    args = [
        "dbt",
        "build",
        "--project-dir",
        project,
        "--profiles-dir",
        profiles,
        "--select",
        "state:modified+",
        "--defer",
        "--state",
        str(state),
        "--target",
        "prod",
    ]
    if job.full_refresh:
        args.append("--full-refresh")
    # State-carrying apply: record the selection with the same --state dir
    # the build compares against (the upstream fetch task materializes it).
    return _selection_record_command(project, profiles, state, job.target) + shlex.join(args)


def _fetch_prod_state_callable(project: str) -> Callable[..., None]:
    def _fetch(**_context) -> None:
        fetch_prod_state(project, _apply_state_dir(Path(project)))

    return _fetch


def _publish_prod_state_callable(project: str) -> Callable[..., None]:
    def _publish(**_context) -> None:
        publish_prod_state(project)

    return _publish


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


def _approval_gate_callable(job_name: str, mount: Path | None = None) -> Callable[..., bool]:
    """Sensor poke for ``await_approval`` (add-prod-apply-approval D1/D2).

    First poke of a record-less run (the scheduler path) creates the record
    with the ``scheduler`` sentinel as requester, then waits. ``approved``
    passes; ``rejected`` fails the task immediately without retries
    (``AirflowFailException`` — the run snapshots as failed and the prod
    chain never runs); ``pending`` keeps waiting. Record-read errors raise
    normally and inherit default retries.

    Airflow is imported lazily: this module stays importable without it.
    """

    def _gate(**context) -> bool:
        run_id = str(context["run_id"])
        target = ARTIFACTS_MOUNT if mount is None else mount  # module global: redirectable in tests
        record = approvals.read(run_id, target)
        if record is None:
            approvals.create(run_id, job_name, approvals.SCHEDULER_REQUESTER, mount=target)
            return False
        status = record.get("status")
        if status == "approved":
            return True
        if status == "rejected":
            from airflow.exceptions import AirflowFailException  # pyrefly: ignore[missing-import]

            raise AirflowFailException(
                f"apply run {run_id!r} was rejected by {record.get('approver')}"
            )
        return False

    return _gate


def _snapshot_callable(dag_id: str, project: str, freshness: bool) -> Callable[..., None]:
    def _snapshot(**context) -> None:
        snapshot_run(
            project,
            dag_id=dag_id,
            run_id=context["run_id"],
            freshness=freshness,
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

    Approval gate (add-prod-apply-approval D1): a gated apply (``apply``
    and not ``approval_exempt``) renders one ``await_approval`` sensor
    ahead of ``fetch_prod_state`` — off the pool, ``mode="reschedule"``,
    ~60 s pokes — so the prod-write chain cannot start until a decision
    releases it. Exempt and non-apply jobs render exactly as without the
    gate.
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
            # Root of the chain, deliberately pool-less: a pending request
            # holds neither an apply-pool slot nor a worker slot while it
            # reschedules between pokes.
            tasks.insert(
                0,
                TaskDefinition(
                    task_id=APPROVAL_GATE_TASK,
                    python_callable=_approval_gate_callable(job.name),
                    sensor_mode=APPROVAL_SENSOR_MODE,
                    poke_interval=APPROVAL_POKE_INTERVAL_S,
                ),
            )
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
