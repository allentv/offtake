"""Control-plane JSON API (add-control-plane-ui, design D1/D3/D5).

Stdlib-only ``ThreadingHTTPServer`` serving the data behind the
control-plane screens. Routing lives in :func:`route_request` — a pure
function tested in-process without binding a socket — and ``ApiHandler``
adapts it to HTTP, returning a JSON error envelope for every failure path:
404/405 for routes, 500 for job-spec failures, 502 for an unreachable or
malformed Airflow API behind the run-history proxy (design D3).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlsplit

from . import alerts, artifacts, auth, lineage, oidc, rbac
from .cli import _project_identity
from .jobspec import Job, JobSpecError, load_job_spec
from .orchestrators.airflow import (
    JOB_RETRIES_DEFAULT,
    JOB_RETRIES_ENV,
    AirflowAdapter,
    find_run,
    list_run_steps,
    list_runs,
)
from .snapshot import (
    ARTIFACTS_MOUNT,
    FRESHNESS_FILE,
    find_freshness_snapshot,
    find_run_snapshot,
)

log = logging.getLogger(__name__)

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
JOBS_FILE_NAME = "offtake.jobs.yml"
HOST = "0.0.0.0"
PORT = 8081

# Environment labels (design D3): job-spec validation guarantees
# target 'prod' <=> apply: true, so the target alone decides the label.
PROD_LABEL = "Production"
NONPROD_LABEL = "Dev/CI"

# D5: adapter states → dbt Cloud chip vocabulary, mapped in exactly one
# function so a state reads the same on every screen.
STATUS_CHIPS = {
    "queued": "Queued",
    "running": "Running",
    "success": "Success",
    "failed": "Error",
}

Json = dict[str, Any]

# Snapshot artifact names the run-detail links may request (D3 allowlist).
ALLOWED_ARTIFACTS = frozenset({"manifest.json", "run_results.json"})


class ArtifactPayload(dict[str, Any]):
    """Parsed snapshot artifact; the handler sends it as a download (D3)."""

    def __init__(self, data: dict[str, Any], filename: str) -> None:
        super().__init__(data)
        self.filename = filename


class CookiePayload(dict[str, Any]):
    """JSON payload that also carries a Set-Cookie header (add-login D5)."""

    def __init__(self, data: dict[str, Any], cookie: str) -> None:
        super().__init__(data)
        self.cookie = cookie


class RedirectPayload(dict[str, Any]):
    """302 redirect — empty body, optional Set-Cookie (add-login D5)."""

    def __init__(self, location: str, cookie: str | None = None) -> None:
        super().__init__({})
        self.location = location
        self.cookie = cookie


class ApiError(Exception):
    """Domain error carrying its JSON envelope response."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def default_jobs_file() -> Path:
    return Path(os.environ.get(PROJECT_DIR_ENV, ".")) / JOBS_FILE_NAME


def chip_for_state(state: object) -> str:
    """Map one orchestrator state to its dbt Cloud status chip (D5).

    An unrecognized state surfaces as Error — visible, never a silent
    success. Starting/Cancelled appear only when the orchestrator reports a
    distinguishable state; no UI-side guessing.
    """
    return STATUS_CHIPS.get(str(state), "Error")


def job_payload(job: Job) -> Json:
    return {
        "name": job.name,
        "schedule": job.schedule,
        "dbt_args": job.dbt_args(),
        # target + defer feed the environments matrix (design D4 joins them
        # from this payload instead of a second endpoint).
        "target": job.target,
        "defer": job.defer,
        "freshness": job.freshness,
        "docs_refresh": job.docs_refresh,
        "apply": job.apply,
        "environment": PROD_LABEL if job.target == "prod" else NONPROD_LABEL,
    }


def _duration_seconds(start: object, end: object) -> float | None:
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        elapsed = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except ValueError:
        return None
    return max(elapsed.total_seconds(), 0.0)


def run_payload(run: Json) -> Json:
    return {
        "run_id": run.get("dag_run_id"),
        "job": run.get("dag_id"),
        "state": run.get("state"),
        "status": chip_for_state(run.get("state")),
        "trigger": run.get("run_type"),
        "start_date": run.get("start_date"),
        "end_date": run.get("end_date"),
        "duration_seconds": _duration_seconds(run.get("start_date"), run.get("end_date")),
    }


# DAG-step states → dbt Cloud chip vocabulary (run-monitoring spec: the run
# detail shows each step's state; a pending step has not run yet, so it
# reads Queued rather than as a failure).
STEP_STATUS = {
    "queued": "Queued",
    "scheduled": "Queued",
    "running": "Running",
    "restarting": "Running",
    "up_for_retry": "Running",
    "up_for_reschedule": "Running",
    "deferred": "Running",
    "success": "Success",
    "failed": "Error",
    "upstream_failed": "Error",
    "skipped": "Cancelled",
    "removed": "Cancelled",
}


def step_status(state: object) -> str:
    if state is None:
        return "Queued"
    return STEP_STATUS.get(str(state), "Error")


def step_payload(step: Json) -> Json:
    return {
        "task": step.get("task_id"),
        "state": step.get("state"),
        "status": step_status(step.get("state")),
        "duration_seconds": step.get("duration"),
        "start_date": step.get("start_date"),
    }


def _steps_payload(steps: list[Json]) -> list[Json]:
    """Timeline order: earliest start first, never-started steps last."""
    ordered = sorted(steps, key=lambda step: (step.get("start_date") is None, str(step.get("start_date") or "")))
    return [step_payload(step) for step in ordered]


def _error(status: int, code: str, message: str) -> tuple[int, Json]:
    return status, {"error": {"code": code, "message": message}}


def _require_method(method: str, allowed: str, path: str) -> None:
    if method != allowed:
        raise ApiError(405, "method_not_allowed", f"{method} not allowed for {path}")


def _json_body(body: bytes | None) -> Json:
    """Parse an optional JSON-object request body (400 envelope otherwise)."""
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError:
        raise ApiError(400, "invalid_request", "request body must be JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_request", "request body must be a JSON object")
    return cast(Json, data)


def _session(cookie: str | None) -> tuple[int, Json]:
    """``GET /api/auth/session`` — identity seam (add-login D7) + live roles (add-rbac D8).

    Roles are read through the same accessor the guard uses: fresh on every
    call, never carried in the session itself.
    """
    session = auth.session_from_cookie(cookie)
    if session is None:
        raise ApiError(401, "unauthorized", "not authenticated")
    subject = str(session["subject"])
    role = rbac.role_of(subject)
    return 200, {"subject": session["subject"], "method": session["method"], "roles": [role] if role else []}


def _login(body: bytes | None, client: str | None) -> tuple[int, Json]:
    """``POST /api/auth/login`` — password sign-in (add-login D3).

    Errors stay deliberately generic (no account enumeration) and the
    failed-attempt limiter rejects a blocked key regardless of credentials.
    """
    data = _json_body(body)
    username = data.get("username")
    password = data.get("password")
    if not isinstance(username, str) or not isinstance(password, str) or not username:
        raise ApiError(400, "invalid_request", "username and password are required")
    retry_after = auth.throttle_retry_after(client, username)
    if retry_after is not None:
        raise ApiError(429, "throttled", f"too many failed attempts; retry in {int(retry_after) + 1}s")
    if not auth.verify_password(username, password):
        auth.record_failure(client, username)
        raise ApiError(401, "invalid_credentials", "authentication failed")
    auth.clear_failures(client, username)
    token = auth.create_session(username, "password")
    return 200, CookiePayload({"subject": username, "method": "password"}, auth.session_cookie(token))


def _logout(cookie: str | None) -> tuple[int, Json]:
    """``POST /api/auth/logout`` — revoke server-side state and cookie (D2)."""
    auth.destroy_session(cookie)
    return 200, CookiePayload({"ok": True}, auth.clear_cookie())


def _trigger_job(name: str, jobs_file: Path | None, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``POST /api/jobs/{name}/run`` — start a run, return its id (D3)."""
    spec = load_job_spec(jobs_file or default_jobs_file())
    job = next((candidate for candidate in spec.jobs if candidate.name == name), None)
    if job is None:
        raise ApiError(404, "not_found", f"unknown job: {name!r}")
    if job.apply:
        # Apply refinement (add-rbac D2): the guard admits the trigger under
        # run-dev; the loaded spec's own apply flag is the one thing the
        # static table cannot know — it demands prod-apply (admin) here.
        _require_permission(identity, "prod-apply", f"POST /api/jobs/{name}/run")
    return 200, {"run_id": AirflowAdapter().trigger(name)}


def _rerun(run_id: str, jobs_file: Path | None, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``POST /api/runs/{run_id}/rerun`` — re-trigger the run's own job."""
    run = find_run(run_id)
    if run is None:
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
        _require_permission(identity, "prod-apply", f"POST /api/runs/{run_id}/rerun")
    return 200, {"run_id": AirflowAdapter().trigger(job)}


def _runs_list(query: dict[str, list[str]], jobs_file: Path | None) -> tuple[int, Json]:
    job = query.get("job", [None])[0]
    if job is not None:
        spec = load_job_spec(jobs_file or default_jobs_file())
        if all(candidate.name != job for candidate in spec.jobs):
            raise ApiError(404, "not_found", f"unknown job: {job!r}")
    return 200, {"runs": [run_payload(run) for run in list_runs(job)]}


def _read_results(snapshot: Path) -> list[Json] | None:
    """Node results from the snapshot's run_results.json, or None.

    Missing or malformed content logs a warning and degrades to None — the
    UI renders its empty state, the endpoint never 500s (task 2.4).
    """
    path = snapshot / "run_results.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("run results unreadable at %s: %s", path, exc)
        return None
    results = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(results, list) or not all(isinstance(entry, dict) for entry in results):
        log.warning("unexpected run results shape at %s", path)
        return None
    return results


def _read_step_logs(snapshot: Path) -> dict[str, str] | None:
    """Latest attempt log per step of the snapshot, or None when absent."""
    logs_dir = snapshot / "logs"
    if not logs_dir.is_dir():
        return None
    steps: dict[str, str] = {}
    for task_dir in sorted(logs_dir.iterdir()):
        if not task_dir.is_dir():
            continue
        attempts = list(task_dir.glob("attempt=*.log"))
        if not attempts:
            continue
        latest = max(attempts, key=lambda p: p.stat().st_mtime)
        try:
            # Airflow's log layout prefixes task dirs with "task_id=" — the
            # viewer labels steps by task name.
            steps[task_dir.name.removeprefix("task_id=")] = latest.read_text(errors="replace")
        except OSError as exc:
            log.warning("step log unreadable at %s: %s", latest, exc)
    return steps or None


def _run_results(run_id: str, mount: Path) -> tuple[int, Json]:
    snapshot = find_run_snapshot(run_id, mount)
    if snapshot is None:
        return 200, {"run_id": run_id, "results": None, "logs": None}
    return 200, {
        "run_id": run_id,
        "results": _read_results(snapshot),
        "logs": _read_step_logs(snapshot),
    }


def _run_artifact(run_id: str, name: str, mount: Path) -> tuple[int, Json]:
    if name not in ALLOWED_ARTIFACTS:
        raise ApiError(404, "not_found", f"unknown artifact: {name!r}")
    snapshot = find_run_snapshot(run_id, mount)
    if snapshot is None:
        raise ApiError(404, "not_found", f"no snapshot for run: {run_id!r}")
    path = snapshot / name
    if not path.is_file():
        raise ApiError(404, "not_found", f"artifact not found: {name!r}")
    try:
        content = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("artifact unreadable at %s: %s", path, exc)
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}") from None
    if not isinstance(content, dict):
        raise ApiError(404, "not_found", f"artifact unreadable: {name!r}")
    return 200, ArtifactPayload(content, name)


def _lineage_graph(mount: Path) -> tuple[int, Json]:
    """``GET /api/lineage`` — stripped graph, newest snapshot manifest first (D2)."""
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    manifest = lineage.find_manifest(mount, project)
    if manifest is None:
        raise ApiError(404, "not_found", "no lineage manifest available")
    payload = lineage.graph_payload(manifest)
    if payload is None:
        raise ApiError(404, "not_found", "lineage manifest unreadable")
    return 200, payload


def _blast_radius(run_id: str, mount: Path) -> tuple[int, Json]:
    """``GET /api/runs/{run_id}/blast-radius`` — the run's persisted selection (D2)."""
    snapshot = find_run_snapshot(run_id, mount)
    if snapshot is None:
        raise ApiError(404, "not_found", f"no snapshot for run: {run_id!r}")
    payload = lineage.blast_radius(snapshot)
    if payload is None:
        raise ApiError(404, "not_found", f"no blast radius for run: {run_id!r}")
    return 200, payload


def _freshness(mount: Path) -> tuple[int, Json]:
    """Latest freshness snapshot + when it was produced (design D3/D4)."""
    snapshot = find_freshness_snapshot(mount)
    empty: Json = {"produced_at": None, "results": None}
    if snapshot is None:
        return 200, empty
    path = snapshot / FRESHNESS_FILE
    try:
        raw = json.loads(path.read_text())
        results = raw.get("results") if isinstance(raw, dict) else raw
    except (OSError, ValueError) as exc:
        log.warning("freshness results unreadable at %s: %s", path, exc)
        return 200, empty
    if not isinstance(results, list):
        log.warning("unexpected freshness results shape at %s", path)
        return 200, empty
    produced_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
    return 200, {"produced_at": produced_at, "results": results}


def _find_catalog(mount: Path, project: str) -> Path | None:
    """Locate the catalog to serve (design D3).

    The project's ``prod`` environment wins whenever its catalog exists;
    otherwise the newest ``<project>/<env>/catalog.json`` by mtime — the
    lineage freshness rule. Local views only: the run-artifacts mount and
    a filesystem artifact-store root; an ``s3://`` root stays out of the
    read path (no network), mirroring ``lineage.find_manifest``.
    """
    roots = [mount]
    store = artifacts.artifacts_root()
    if not artifacts.is_s3_uri(store) and Path(store) != mount:
        roots.append(Path(store))
    for root in roots:
        prod = root / project / "prod" / "catalog.json"
        if prod.is_file():
            return prod
    candidates = [path for root in roots for path in root.glob("*/*/catalog.json") if path.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _catalog(mount: Path) -> tuple[int, Json]:
    """``GET /api/catalog`` — the persisted catalog, served as-is (design D3/D4).

    An absent or unparseable catalog degrades to the standard 404 envelope
    — never a 500.
    """
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    path = _find_catalog(mount, project)
    if path is None:
        raise ApiError(404, "not_found", "no catalog available")
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("catalog unreadable at %s: %s", path, exc)
        raise ApiError(404, "not_found", "catalog unreadable") from None
    if not isinstance(payload, dict):
        raise ApiError(404, "not_found", "catalog unreadable")
    return 200, payload


def _environments() -> tuple[int, Json]:
    """``GET /api/environments`` — inventory + prod bootstrap + context.

    Inventory from the artifact store (design D1); the prod status is
    derived from it, never stored (D2); context fields are what this
    service actually knows (D3).
    """
    project = _project_identity(Path(os.environ.get(PROJECT_DIR_ENV, ".")))
    root = artifacts.artifacts_root()
    environments = [
        {
            "key": key,
            "has_manifest": has_manifest,
            "has_catalog": has_catalog,
            "last_written": last_written.isoformat() if last_written else None,
        }
        for key, has_manifest, has_catalog, last_written in artifacts.list_environments(root, project)
    ]
    prod = next((env for env in environments if env["key"] == "prod"), {})
    seeded = bool(prod.get("has_manifest"))
    return 200, {
        "environments": environments,
        "prod": {"seeded": seeded, "last_written": prod.get("last_written") if seeded else None},
        "context": {
            "artifacts_root": root,
            "s3": artifacts.is_s3_uri(root),
            "dev_environment": artifacts.dev_environment(),
            "job_retries": int(os.environ.get(JOB_RETRIES_ENV, str(JOB_RETRIES_DEFAULT))),
        },
    }


def _actor(identity: rbac.Identity | None) -> str | None:
    return identity.subject if identity is not None else None


def _roles_list() -> tuple[int, Json]:
    """``GET /api/roles`` — every assignment (add-rbac D6; admin-gated by the guard)."""
    return 200, {"roles": [{"subject": subject, "role": role} for subject, role in rbac.assignments()]}


def _roles_put(subject: str, body: bytes | None, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``PUT /api/roles/{subject}`` — set a role; 400 unknown role, 409 last admin."""
    data = _json_body(body)
    role = data.get("role")
    if not isinstance(role, str):
        raise ApiError(400, "bad_request", "role is required")
    try:
        old = rbac.set_role(subject, role)
    except rbac.UnknownRole:
        raise ApiError(400, "bad_request", f"unknown role: {role!r}") from None
    except rbac.LastAdminConflict:
        raise ApiError(409, "conflict", f"cannot demote {subject!r}: it is the only admin") from None
    rbac.emit_auth_event("role.changed", actor=_actor(identity), target=subject, old=old, new=role)
    return 200, {"subject": subject, "role": role, "previous": old}


def _roles_delete(subject: str, identity: rbac.Identity | None) -> tuple[int, Json]:
    """``DELETE /api/roles/{subject}`` — revoke; 409 when the last admin would go."""
    try:
        old = rbac.revoke_role(subject)
    except rbac.LastAdminConflict:
        raise ApiError(409, "conflict", f"cannot revoke {subject!r}: it is the only admin") from None
    if old is None:
        raise ApiError(404, "not_found", f"no role assigned to {subject!r}")
    rbac.emit_auth_event("role.changed", actor=_actor(identity), target=subject, old=old, new=None)
    return 200, {"subject": subject, "role": None, "previous": old}


def _route(
    method: str,
    target: str,
    jobs_file: Path | None,
    mount: Path,
    *,
    cookie: str | None = None,
    body: bytes | None = None,
    client: str | None = None,
    identity: rbac.Identity | None = None,
) -> tuple[int, Json]:
    parts = urlsplit(target)
    path = parts.path
    segments = [segment for segment in path.split("/") if segment]

    if path == "/api/health":
        _require_method(method, "GET", path)
        return 200, {"status": "ok"}

    if path == "/api/version":
        # Version pin (add-dev-proxy D7 contract): public like health so a
        # pre-grant `offtake doctor` can compare local dbt against the stack.
        _require_method(method, "GET", path)
        return 200, {"dbt_version": os.environ.get("OFFTAKE_DBT_VERSION")}

    if path == "/api/auth/session":
        _require_method(method, "GET", path)
        return _session(cookie)

    if path == "/api/auth/login":
        _require_method(method, "POST", path)
        return _login(body, client)

    if path == "/api/auth/logout":
        _require_method(method, "POST", path)
        return _logout(cookie)

    if path == "/api/auth/methods":
        # Login-screen config state (add-login): which methods can
        # authenticate this deployment — presence only, no config values.
        _require_method(method, "GET", path)
        return 200, {"password": auth.accounts_configured(), "oidc": oidc.configured()}

    if path == "/api/auth/oidc/start":
        # Browser navigations: 302 to the provider (add-login D4/D5).
        _require_method(method, "GET", path)
        next_url = parse_qs(parts.query).get("next", [""])[0]
        return 302, RedirectPayload(oidc.start(next_url))

    if path == "/api/auth/oidc/callback":
        # Successful round trip carries the session cookie on the redirect
        # back into the SPA; every failure lands on /login without one.
        _require_method(method, "GET", path)
        location, token = oidc.callback(parse_qs(parts.query))
        return 302, RedirectPayload(location, auth.session_cookie(token) if token else None)

    if path == "/api/jobs":
        _require_method(method, "GET", path)
        spec = load_job_spec(jobs_file or default_jobs_file())
        return 200, {"jobs": [job_payload(job) for job in spec.jobs]}

    if path == "/api/freshness":
        _require_method(method, "GET", path)
        return _freshness(mount)

    if path == "/api/lineage":
        _require_method(method, "GET", path)
        return _lineage_graph(mount)

    if path == "/api/catalog":
        _require_method(method, "GET", path)
        return _catalog(mount)

    if path == "/api/environments":
        # Environment settings (add-environment-settings, design D1/D2/D3).
        _require_method(method, "GET", path)
        return _environments()

    if path == "/api/alerts/channels":
        # Notification settings (add-notification-settings, design D3):
        # presence booleans only — no env value ever serializes.
        _require_method(method, "GET", path)
        return 200, alerts.configured_channels()

    if path == "/api/alerts/test":
        # Design D2: synchronous per-channel outcomes; unconfigured is a
        # dedicated envelope code and nothing is sent.
        _require_method(method, "POST", path)
        if not alerts.channels_configured():
            raise ApiError(
                400,
                "unconfigured",
                f"no alert channel is configured: set {alerts.SLACK_WEBHOOK_ENV} "
                f"and/or {alerts.SMTP_HOST_ENV}",
            )
        return 200, alerts.send_test()

    if segments[:2] == ["api", "roles"]:
        # add-rbac D6: list, assign, revoke — all admin-gated by the guard,
        # method-gated here (405), last-admin/role-name rules in the store.
        if len(segments) == 2:
            _require_method(method, "GET", path)
            return _roles_list()
        if len(segments) == 3:
            target = unquote(segments[2])
            if method == "PUT":
                return _roles_put(target, body, identity)
            if method == "DELETE":
                return _roles_delete(target, identity)
            _require_method(method, "PUT", path)

    if segments[:2] == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
        _require_method(method, "POST", path)
        return _trigger_job(unquote(segments[2]), jobs_file, identity)

    if segments[:2] == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
        _require_method(method, "POST", path)
        return _rerun(unquote(segments[2]), jobs_file, identity)

    if segments[:2] == ["api", "runs"]:
        if len(segments) == 4 and segments[3] == "results":
            _require_method(method, "GET", path)
            return _run_results(unquote(segments[2]), mount)
        if len(segments) == 4 and segments[3] == "blast-radius":
            _require_method(method, "GET", path)
            return _blast_radius(unquote(segments[2]), mount)
        if len(segments) == 5 and segments[3] == "artifacts":
            _require_method(method, "GET", path)
            return _run_artifact(unquote(segments[2]), unquote(segments[4]), mount)
        _require_method(method, "GET", path)
        if len(segments) == 2:
            return _runs_list(parse_qs(parts.query), jobs_file)
        if len(segments) == 3:
            run_id = unquote(segments[2])
            run = find_run(run_id)
            if run is None:
                raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
            steps = list_run_steps(str(run["dag_id"]), run_id)
            return 200, {"run": run_payload(run), "steps": _steps_payload(steps)}

    raise ApiError(404, "not_found", f"no route for {method} {path}")


# add-login D1: one enforcement point. Everything but health, the version
# pin, and the auth routes themselves needs a live session; the SPA turns
# a 401 into a /login redirect.
PUBLIC_PATHS = frozenset({"/api/health", "/api/version"})

# add-rbac D1/D2: one authorization point, right after the 401 guard.
# EXEMPT is returned only for the public paths above (never reached by the
# guard — needs_session excludes exactly those); None means "undeclared"
# and defaults to admin at the guard — the fail-closed rule for future
# endpoints. Method mismatches on declared routes also read as None: the
# 405 from _route is then admin-only, which costs nothing (no side effect).
EXEMPT = "exempt"

_READ_PATHS = frozenset({"/api/jobs", "/api/freshness", "/api/lineage", "/api/catalog"})
_SETTINGS_PATHS = frozenset({"/api/environments", "/api/alerts/channels"})


def declared_permission(method: str, path: str) -> str | None:
    """Permission demanded by (method, path); EXEMPT for public routes; None = undeclared."""
    if path in PUBLIC_PATHS or path.startswith("/api/auth/"):
        return EXEMPT
    segments = [segment for segment in path.split("/") if segment]
    if segments[:2] == ["api", "roles"]:
        return "roles"
    if segments[:2] == ["api", "develop"] and method == "POST":
        return "run-dev"  # add-develop-preview routes (spec: developer)
    if segments[:2] == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
        return "run-dev" if method == "POST" else None
    if segments[:2] == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
        return "run-dev" if method == "POST" else None
    if method == "POST":
        return "settings" if path == "/api/alerts/test" else None
    if method != "GET":
        return None
    if segments[:2] == ["api", "runs"] or path in _READ_PATHS:
        return "read"
    if path in _SETTINGS_PATHS or path == "/api/alerts/test":
        return "settings"
    return None


def _denial_message(identity: rbac.Identity | None, required: str) -> str:
    if identity is None:
        return f"no authenticated identity holds {required!r}"
    role = rbac.role_of(identity.subject)
    if role is None:
        return f"no role is assigned to subject {identity.subject!r}"
    if identity.kind == "machine":
        return f"machine credential scopes for {identity.subject!r} do not grant {required!r}"
    return f"subject {identity.subject!r} with role {role!r} lacks the {required!r} permission"


def _require_permission(identity: rbac.Identity | None, required: str, route: str) -> None:
    """Raise the 403 envelope unless the identity holds ``required`` (add-rbac D1).

    The route guard and the apply refinement share this path so every
    denial emits its audit event (D7) and no denial can skip the seam.
    """
    if identity is not None and required in rbac.effective_permissions(identity):
        return
    rbac.emit_auth_event(
        "authorization.denied",
        subject=_actor(identity),
        permission=required,
        route=route,
        decision="deny",
    )
    raise ApiError(403, "forbidden", _denial_message(identity, required))


def route_request(
    method: str,
    target: str,
    *,
    jobs_file: Path | None = None,
    mount: Path | None = None,
    cookie: str | None = None,
    body: bytes | None = None,
    client: str | None = None,
    identity: rbac.Identity | None = None,
) -> tuple[int, Json]:
    """Route one request to its (status, JSON payload). No socket I/O.

    Order is fixed (add-rbac D1): establish identity (401), authorize it
    against the route's declared permission (403), then dispatch. The
    identity defaults to the session subject; ``identity=`` carries a
    machine credential instead (seam for add-machine-credentials).
    """
    try:
        path = urlsplit(target).path
    except ValueError:
        # A malformed request-target (e.g. an unparseable authority) must
        # still reach the guard: fall back to the raw target as a path, so
        # it classifies as undeclared — admin — instead of crashing first.
        path = target.partition("?")[0]
    if identity is None:
        session = auth.session_from_cookie(cookie)
        if session is not None:
            identity = rbac.Identity(subject=str(session["subject"]))
    needs_session = path not in PUBLIC_PATHS and not path.startswith("/api/auth/")
    try:
        if needs_session and identity is None:
            raise ApiError(401, "unauthorized", "authentication required")
        if needs_session:
            # needs_session excludes exactly the EXEMPT routes, so the
            # declared permission here is a real one or None (→ admin).
            required = declared_permission(method, path)
            _require_permission(identity, "admin" if required is None else required, f"{method} {path}")
        return _route(
            method,
            target,
            jobs_file,
            mount if mount is not None else ARTIFACTS_MOUNT,
            cookie=cookie,
            body=body,
            client=client,
            identity=identity,
        )
    except ApiError as exc:
        return exc.status, {"error": {"code": exc.code, "message": str(exc)}}
    except JobSpecError as exc:
        log.warning("job spec unavailable: %s", exc)
        return _error(500, "internal_error", f"job spec unavailable: {exc}")
    except artifacts.ArtifactStoreError as exc:
        log.warning("artifact store unavailable: %s", exc)
        return _error(500, "internal_error", str(exc))
    except urllib.error.HTTPError as exc:
        log.warning("airflow API error: %s", exc)
        return _error(502, "upstream_error", f"airflow API returned HTTP {exc.code}")
    except urllib.error.URLError as exc:
        log.warning("airflow API unreachable: %s", exc)
        return _error(502, "upstream_error", f"airflow API unreachable: {exc}")
    except OSError as exc:
        log.warning("internal error: %s", exc)
        return _error(500, "internal_error", f"internal error: {exc}")
    except (ValueError, KeyError) as exc:
        log.warning("malformed upstream response: %s", exc)
        return _error(502, "upstream_error", f"malformed airflow response: {exc}")


class ControlPlaneServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], jobs_file: Path) -> None:
        super().__init__(server_address, ApiHandler)  # type: ignore[name-defined]
        self.jobs_file = jobs_file


class ApiHandler(BaseHTTPRequestHandler):
    def _dispatch(self, method: str) -> None:
        server = cast(ControlPlaneServer, self.server)
        length = int(self.headers.get("Content-Length") or 0)
        request_body = self.rfile.read(length) if length > 0 else None
        status, payload = route_request(
            method,
            self.path,
            jobs_file=server.jobs_file,
            cookie=self.headers.get("Cookie"),
            body=request_body,
            client=self.client_address[0],
        )
        self.send_response(status)
        if isinstance(payload, RedirectPayload):
            # D5: OIDC redirects carry no body; the cookie rides along when
            # the callback establishes a session.
            self.send_header("Location", payload.location)
            if payload.cookie:
                self.send_header("Set-Cookie", payload.cookie)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if isinstance(payload, ArtifactPayload):
            self.send_header("Content-Disposition", f'attachment; filename="{payload.filename}"')
        if isinstance(payload, CookiePayload):
            self.send_header("Set-Cookie", payload.cookie)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    rbac.load()  # startup: read the role store, seed bootstrap admins once (add-rbac D4)
    jobs_file = default_jobs_file()
    server = ControlPlaneServer((HOST, PORT), jobs_file)
    log.info("listening on %s:%s (jobs file: %s)", HOST, PORT, jobs_file)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
