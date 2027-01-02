"""Run triggers, reruns, listings, detail, and apply decisions (design D3)."""

from __future__ import annotations

from pathlib import Path

from .. import approvals, audit, rbac
from ..jobspec import JobSpecError, load_job_spec
from ..orchestrators.airflow import (
    RUNS_LOOKUP_LIMIT,
    AirflowAdapter,
    fetch_step_log,
    find_run,
    list_run_steps,
    list_runs,
    new_run_id,
)
from .auth import _audit_actor, _require_permission
from .payloads import ApiError, Json, _json_body, _steps_payload, default_jobs_file, run_payload


def _approval_by_run(root: Path | str) -> dict[str, str]:
    """One store listing per list call: run id → approval status (D2)."""
    return {
        str(record.get("run_id")): str(record.get("status"))
        for record in approvals.list_records(root=root)
        if record.get("run_id") is not None and record.get("status") is not None
    }


def _trigger_job(
    name: str, jobs_file: Path | None, identity: rbac.Identity | None, root: Path | str
) -> tuple[int, Json]:
    """``POST /api/jobs/{name}/run`` — start a run, return its id (D3).

    A gated apply (``apply`` and not ``approval_exempt``) allocates its run
    id and persists the approval record with the authenticated principal as
    requester *before* triggering (add-prod-apply-approval D2), so a record
    never goes missing for a run it created.
    """
    subject, actor_type = _audit_actor(identity)
    spec = load_job_spec(jobs_file or default_jobs_file())
    job = next((candidate for candidate in spec.jobs if candidate.name == name), None)
    if job is None:
        audit.emit(
            identity=subject,
            actor_type=actor_type,
            action="run.trigger",
            target=f"job:{name}",
            outcome="failure",
            detail={"reason": f"unknown job: {name!r}"},
        )
        raise ApiError(404, "not_found", f"unknown job: {name!r}")
    if job.apply:
        # Apply refinement (add-rbac D2): the guard admits the trigger under
        # run-dev; the loaded spec's own apply flag is the one thing the
        # static table cannot know — it demands prod-apply (admin) here.
        refinement = identity
        if identity is not None and identity.kind == "machine":
            # Layering (add-machine-credentials D3): the guard admitted this
            # machine through registry scopes ∩ its subject's fresh roles;
            # the refinement is a permission demand, and permission authority
            # for a machine is its subject's roles — so evaluate it as that
            # subject (human kind), since delta scopes (ci:run …) never
            # intersect rbac's permission vocabulary.
            refinement = rbac.Identity(identity.subject)
        _require_permission(refinement, "prod-apply", f"POST /api/jobs/{name}/run")
    gated = job.apply and not job.approval_exempt
    if gated:
        allocated = new_run_id(name)
        approvals.create(allocated, name, subject, root=root)
        run_id = AirflowAdapter().trigger(name, run_id=allocated)
    else:
        run_id = AirflowAdapter().trigger(name)
    audit.emit(
        identity=subject,
        actor_type=actor_type,
        action="run.trigger",
        target=f"job:{name}",
        outcome="success",
        detail={"run_id": run_id},
    )
    payload: Json = {"run_id": run_id}
    if gated:
        payload["approval"] = "pending"
    return 200, payload


def _rerun(
    run_id: str, jobs_file: Path | None, identity: rbac.Identity | None, root: Path | str
) -> tuple[int, Json]:
    """``POST /api/runs/{run_id}/rerun`` — re-trigger the run's own job."""
    subject, actor_type = _audit_actor(identity)
    run = find_run(run_id)
    if run is None:
        audit.emit(
            identity=subject,
            actor_type=actor_type,
            action="run.rerun",
            target=f"run:{run_id}",
            outcome="failure",
            detail={"reason": f"unknown run: {run_id!r}"},
        )
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    job = run.get("dag_id")
    if not isinstance(job, str) or not job:
        raise ValueError(f"run {run_id!r} carries no dag_id")
    # Apply refinement (add-rbac D2): rerunning an apply run demands
    # prod-apply. A spec that cannot be read cannot prove the run is not an
    # apply run — fail closed to the admin check instead of open.
    try:
        spec = load_job_spec(jobs_file or default_jobs_file())
    except (JobSpecError, OSError):
        spec = None
    entry = next((candidate for candidate in spec.jobs if candidate.name == job), None) if spec else None
    if spec is None or (entry is not None and entry.apply):
        refinement = identity
        if identity is not None and identity.kind == "machine":
            # Layering (add-machine-credentials D3): same rule as the trigger
            # above — a machine's permission authority is its subject's roles,
            # evaluated as that subject (human kind).
            refinement = rbac.Identity(identity.subject)
        _require_permission(refinement, "prod-apply", f"POST /api/runs/{run_id}/rerun")
    # Approval gate (add-prod-apply-approval D2): a rerun of a gated apply
    # is a fresh request with its own record. When the spec cannot be read
    # the gate cannot be classified here — the DAG's await_approval sensor
    # still gates the run itself (D1), so enforcement never depends on this.
    gated = entry is not None and entry.apply and not entry.approval_exempt
    if gated:
        allocated = new_run_id(job)
        approvals.create(allocated, job, subject, root=root)
        triggered = AirflowAdapter().trigger(job, run_id=allocated)
    else:
        triggered = AirflowAdapter().trigger(job)
    audit.emit(
        identity=subject,
        actor_type=actor_type,
        action="run.rerun",
        target=f"run:{run_id}",
        outcome="success",
        detail={"run_id": triggered},
    )
    payload: Json = {"run_id": triggered}
    if gated:
        payload["approval"] = "pending"
    return 200, payload


def _runs_list(query: dict[str, list[str]], jobs_file: Path | None, root: Path | str) -> tuple[int, Json]:
    job = query.get("job", [None])[0]
    if job is not None:
        spec = load_job_spec(jobs_file or default_jobs_file())
        if all(candidate.name != job for candidate in spec.jobs):
            raise ApiError(404, "not_found", f"unknown job: {job!r}")
    approvals_by_run = _approval_by_run(root)
    return 200, {
        "runs": [
            run_payload(run, approvals_by_run.get(str(run.get("dag_run_id"))))
            for run in list_runs(job)
        ]
    }


# add-prod-apply-approval (spec): a pending request can only be released
# into the pool while its run is still awaiting — approve on a terminal
# run is 409 ``run_not_awaiting``; reject always closes the record.
TERMINAL_RUN_STATES = frozenset({"success", "failed"})


def _apply_requests(query: dict[str, list[str]], root: Path | str) -> tuple[int, Json]:
    """``GET /api/apply-requests[?status=...]`` — approval records (spec).

    Undecided by default. Records whose runs no longer exist are dropped:
    they can no longer be decided against a live run (spec: run removed →
    absent from the list, 404 on decide).
    """
    status = query.get("status", ["pending"])[0]
    allowed = ("pending", "approved", "rejected", "all")
    if status not in allowed:
        raise ApiError(400, "invalid_request", f"status must be one of {', '.join(allowed)}")
    records = approvals.list_records(root=root)
    if status != "all":
        records = [record for record in records if record.get("status") == status]
    if not records:
        return 200, {"apply_requests": []}
    live = {run.get("dag_run_id") for run in list_runs(limit=RUNS_LOOKUP_LIMIT)}
    return 200, {"apply_requests": [record for record in records if record.get("run_id") in live]}


def _apply_decision(
    run_id: str,
    decision: str,
    body: bytes | None,
    root: Path | str,
    identity: rbac.Identity | None,
) -> tuple[int, Json]:
    """``POST /api/apply-requests/{run_id}/approve|reject`` — one admin decision.

    The guard resolved the caller's roles fresh and demanded ``admin``
    (D5's seam); this handler owns the record rules: 404 unknown request
    or vanished run, 409 ``already_decided``, 403 ``separation_of_duties``
    for a self-decision among known identities, 409 ``run_not_awaiting``
    when approve targets a terminal run — then the atomic decide and one
    audit event per decision (spec: decisions emit audit events).
    """
    subject, actor_type = _audit_actor(identity)
    data = _json_body(body)
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise ApiError(400, "invalid_request", "reason must be a string")
    record = approvals.read(run_id, root=root)
    if record is None:
        raise ApiError(404, "not_found", f"no approval request for run: {run_id!r}")
    if record.get("status") != "pending":
        raise ApiError(
            409, "already_decided", f"request for run {run_id!r} is already {record.get('status')}"
        )
    # Separation of duties (spec): a known identity never decides its own
    # request; the scheduler sentinel is a known non-user requester any
    # admin may approve. Roles resolve fresh from the live store.
    requester = str(record.get("requester") or "")
    if requester == subject and rbac.role_of(requester) is not None:
        raise ApiError(
            403,
            "separation_of_duties",
            f"subject {subject!r} requested this apply and cannot approve it",
        )
    run = find_run(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    if decision == "approved" and str(run.get("state")) in TERMINAL_RUN_STATES:
        raise ApiError(
            409,
            "run_not_awaiting",
            f"run {run_id!r} already finished ({run.get('state')}); only a live run can be approved",
        )
    try:
        decided = approvals.decide(run_id, decision, approver=subject, reason=reason, root=root)
    except approvals.NotFound:
        raise ApiError(404, "not_found", f"no approval request for run: {run_id!r}") from None
    except approvals.AlreadyDecided:
        raise ApiError(
            409, "already_decided", f"request for run {run_id!r} is already decided"
        ) from None
    # The audit schema pre-reserves apply.approve/apply.reject for this
    # change (audit-event.v1.json: additive enum edit pinned to its owner).
    action = "apply.approve" if decision == "approved" else "apply.reject"
    detail: Json = {
        "run_id": run_id,
        "job": decided.get("job"),
        "decided_at": decided.get("decided_at"),
    }
    if reason is not None:
        detail["reason"] = reason
    audit.emit(
        identity=subject,
        actor_type=actor_type,
        action=action,
        target=f"run:{run_id}",
        outcome="success",
        detail=detail,
    )
    return 200, decided


def _run_detail(run_id: str, root: Path | str) -> tuple[int, Json]:
    """``GET /api/runs/{run_id}`` — the run payload with approval overlay and ordered steps."""
    run = find_run(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    steps = list_run_steps(str(run["dag_id"]), run_id)
    record = approvals.read(run_id, root=root)
    approval = str(record.get("status")) if record is not None else None
    return 200, {"run": run_payload(run, approval), "steps": _steps_payload(steps)}


# add-run-log-pane D2: fixed contract constants — each response serves the
# window ``[max(offset, end − LOG_WINDOW_MAX_BYTES), end)`` of the step's
# latest-attempt log, and ``next_offset`` is always the absolute end.
LOG_WINDOW_MAX_BYTES = 512 * 1024


def _log_offset(query: dict[str, list[str]]) -> int:
    """``?offset`` — a non-negative byte cursor, default 0 (spec).

    Validated before any upstream call: a malformed cursor is the client's
    error to fix and must not cost an orchestrator round trip.
    """
    raw = query.get("offset", ["0"])[0]
    if not (raw.isascii() and raw.isdigit()):
        raise ApiError(400, "invalid_offset", f"offset must be a non-negative integer: {raw!r}")
    return int(raw)


def _run_logs(run_id: str, step: str, query: dict[str, list[str]]) -> tuple[int, Json]:
    """``GET /api/runs/{run_id}/logs/{step}[?offset=N]`` — the live tail window (D3).

    Three upstream calls per fetch: resolve the run (404 outside the
    lookup window), resolve the step among the run's task instances (404
    when absent), then read the latest attempt's log. A validated step
    that has produced no output answers 200 with empty content — live
    polling never flickers through an error state (spec). Unreachable or
    5xx upstreams propagate to the shared 502 mapping.
    """
    offset = _log_offset(query)
    run = find_run(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    dag_id = str(run["dag_id"])
    instances = list_run_steps(dag_id, run_id)
    match = next((instance for instance in instances if instance.get("task_id") == step), None)
    if match is None:
        raise ApiError(404, "not_found", f"step {step!r} is not part of run {run_id!r}")
    text = fetch_step_log(dag_id, run_id, step, int(match.get("try_number") or 0))
    data = (text or "").encode("utf-8")
    end = len(data)  # absolute end: next_offset always equals the log's byte length
    payload: Json = {"run_id": run_id, "step": step, "next_offset": end}
    if offset >= end:
        payload.update(content="", truncated=False)
        return 200, payload
    start = max(offset, end - LOG_WINDOW_MAX_BYTES)
    payload.update(
        content=data[start:end].decode("utf-8", errors="replace"),
        # truncated = the SERVER skipped bytes the offset asked for (the
        # cap bit into them) — a window starting exactly at the client's
        # own offset omits nothing it requested (spec: appended-bytes poll
        # reports truncated false).
        truncated=start > offset,
    )
    return 200, payload
