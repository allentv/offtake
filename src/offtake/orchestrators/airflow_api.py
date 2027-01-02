"""Airflow REST API operations: auth, run history, and the adapter (M1, D1–D6).

Split out of ``offtake.orchestrators.airflow`` (the facade re-exports every
name, so all existing imports keep working). ``AirflowAdapter`` implements
:class:`offtake.orchestrators.OrchestratorAdapter` against the Airflow 2 REST
API with stdlib ``urllib`` (no new deps); auth and endpoint env are read per
call.
"""

from __future__ import annotations

import ast
import base64
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from offtake import telemetry
from offtake.jobspec import SPEC_VERSION, Job, JobSpec, JobSpecError, parse_job_spec

_LOG = logging.getLogger(__name__)

AIRFLOW_BASE_URL_ENV = "AIRFLOW_BASE_URL"
AIRFLOW_BASE_URL_DEFAULT = "http://localhost:8080/airflow"
API_USER_ENV = "OFFTAKE_AIRFLOW_API_USER"
API_USER_DEFAULT = "offtake"
API_PASSWORD_ENV = "OFFTAKE_AIRFLOW_API_PASSWORD"
JOB_RETRIES_ENV = "OFFTAKE_JOB_RETRIES"
JOB_RETRIES_DEFAULT = 1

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


def _open(path: str, method: str, body: dict | None = None, headers: dict | None = None) -> bytes:
    """One authenticated call against ``{AIRFLOW_BASE_URL}/api/v1`` — raw response bytes.

    Env is read at call time (not import time) so callers and tests control
    the endpoint and credentials; the basic-auth header and 10 s timeout are
    shared verbatim by every caller (``_api_request``, ``fetch_step_log``).
    """
    base = os.environ.get(AIRFLOW_BASE_URL_ENV, AIRFLOW_BASE_URL_DEFAULT).rstrip("/")
    data = json.dumps(body).encode() if body is not None else None
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    # add-grafana-opentelemetry-integration task 4.3: continue the active
    # trace outbound — writes nothing when no span is active (telemetry off).
    telemetry.inject(request_headers)
    request = urllib.request.Request(
        f"{base}/api/v1{path}",
        data=data,
        method=method,
        headers=request_headers,
    )
    credentials = (
        f"{os.environ.get(API_USER_ENV, API_USER_DEFAULT)}:"
        f"{os.environ.get(API_PASSWORD_ENV, '')}"
    )
    token = base64.b64encode(credentials.encode()).decode()
    request.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS) as response:
        return response.read()


def _api_request(method: str, path: str, body: dict | None = None) -> dict:
    return json.loads(_open(path, method, body))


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


def _unwrap_log_content(content: object) -> str | None:
    """The readable log text from one ``content`` field value.

    Recorded against the reference stack (Airflow 2.10.5, compose): the
    JSON ``content`` is a *Python repr* of ``[(host, chunk), …]`` —
    ``str(list_of_tuples)`` with escaped newlines — so serving it raw
    would render ``\\n`` escapes instead of lines. ``literal_eval`` is
    safe (data only) and unwraps it; anything that does not parse (plain
    text when Airflow ignores the Accept header, a bare chunk string) is
    served as-is. A list value (multi-file logs) joins its chunks.
    """
    if isinstance(content, list):
        return "".join(str(chunk) for chunk in content)
    if not isinstance(content, str):
        return None
    if content.lstrip().startswith("[("):
        try:
            parsed = ast.literal_eval(content)
        except (ValueError, SyntaxError):
            return content
        if isinstance(parsed, list):
            text = "".join(chunk for *_host, chunk in parsed if isinstance(chunk, str))
            if text:
                return text
    return content


def fetch_step_log(dag_id: str, run_id: str, step: str, try_number: int) -> str | None:
    """One step's latest-attempt log text, or None when no log resource exists yet.

    ``add-run-log-pane`` D2/D3: ``GET .../taskInstances/{step}/logs/{try}``
    with ``full_content=true`` so one buffered call returns the whole
    attempt (``continuation_token`` reports ``end_of_log: true``) and the
    caller slices its own tail window. Airflow answers its
    ``{content, continuation_token}`` JSON when the Accept header is
    honored and plain text when it is not — both are tolerated. A 404
    means the log resource is missing; a try number below 1 means the
    task has never started, so no attempt log can exist — both map to
    None (the endpoint answers 200 with empty content). Transport errors
    and 5xx propagate for the caller's upstream (502) mapping.
    """
    if try_number < 1:
        # Never-started task instances report try_number 0; upstream would
        # answer 200 with "Try number 0 is invalid." — no output yet, no call.
        return None
    path = (
        f"/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}"
        f"/taskInstances/{quote(step, safe='')}/logs/{try_number}?full_content=true"
    )
    try:
        raw = _open(path, "GET", headers={"Accept": "application/json"})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    try:
        payload = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", errors="replace")
    if isinstance(payload, dict):
        return _unwrap_log_content(payload.get("content"))
    # Not the documented object body: a plain-text response that happens to
    # parse as a JSON scalar is still the log text we were served.
    return raw.decode("utf-8", errors="replace")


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