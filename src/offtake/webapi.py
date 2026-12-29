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
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlsplit

from .jobspec import Job, JobSpecError, load_job_spec
from .orchestrators.airflow import AirflowAdapter, find_run, list_runs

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


def _error(status: int, code: str, message: str) -> tuple[int, Json]:
    return status, {"error": {"code": code, "message": message}}


def _require_method(method: str, allowed: str, path: str) -> None:
    if method != allowed:
        raise ApiError(405, "method_not_allowed", f"{method} not allowed for {path}")


def _trigger_job(name: str, jobs_file: Path | None) -> tuple[int, Json]:
    """``POST /api/jobs/{name}/run`` — start a run, return its id (D3)."""
    spec = load_job_spec(jobs_file or default_jobs_file())
    if all(candidate.name != name for candidate in spec.jobs):
        raise ApiError(404, "not_found", f"unknown job: {name!r}")
    return 200, {"run_id": AirflowAdapter().trigger(name)}


def _rerun(run_id: str) -> tuple[int, Json]:
    """``POST /api/runs/{run_id}/rerun`` — re-trigger the run's own job."""
    run = find_run(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
    job = run.get("dag_id")
    if not isinstance(job, str) or not job:
        raise ValueError(f"run {run_id!r} carries no dag_id")
    return 200, {"run_id": AirflowAdapter().trigger(job)}


def _runs_list(query: dict[str, list[str]], jobs_file: Path | None) -> tuple[int, Json]:
    job = query.get("job", [None])[0]
    if job is not None:
        spec = load_job_spec(jobs_file or default_jobs_file())
        if all(candidate.name != job for candidate in spec.jobs):
            raise ApiError(404, "not_found", f"unknown job: {job!r}")
    return 200, {"runs": [run_payload(run) for run in list_runs(job)]}


def _route(method: str, target: str, jobs_file: Path | None) -> tuple[int, Json]:
    parts = urlsplit(target)
    path = parts.path
    segments = [segment for segment in path.split("/") if segment]

    if path == "/api/health":
        _require_method(method, "GET", path)
        return 200, {"status": "ok"}

    if path == "/api/jobs":
        _require_method(method, "GET", path)
        spec = load_job_spec(jobs_file or default_jobs_file())
        return 200, {"jobs": [job_payload(job) for job in spec.jobs]}

    if segments[:2] == ["api", "jobs"] and len(segments) == 4 and segments[3] == "run":
        _require_method(method, "POST", path)
        return _trigger_job(unquote(segments[2]), jobs_file)

    if segments[:2] == ["api", "runs"] and len(segments) == 4 and segments[3] == "rerun":
        _require_method(method, "POST", path)
        return _rerun(unquote(segments[2]))

    if segments[:2] == ["api", "runs"]:
        _require_method(method, "GET", path)
        if len(segments) == 2:
            return _runs_list(parse_qs(parts.query), jobs_file)
        if len(segments) == 3:
            run_id = unquote(segments[2])
            run = find_run(run_id)
            if run is None:
                raise ApiError(404, "not_found", f"unknown run: {run_id!r}")
            return 200, {"run": run_payload(run)}

    raise ApiError(404, "not_found", f"no route for {method} {path}")


def route_request(method: str, target: str, *, jobs_file: Path | None = None) -> tuple[int, Json]:
    """Route one request to its (status, JSON payload). No socket I/O."""
    try:
        return _route(method, target, jobs_file)
    except ApiError as exc:
        return exc.status, {"error": {"code": exc.code, "message": str(exc)}}
    except JobSpecError as exc:
        log.warning("job spec unavailable: %s", exc)
        return _error(500, "internal_error", f"job spec unavailable: {exc}")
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
        jobs_file = cast(ControlPlaneServer, self.server).jobs_file
        status, payload = route_request(method, self.path, jobs_file=jobs_file)
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    jobs_file = default_jobs_file()
    server = ControlPlaneServer((HOST, PORT), jobs_file)
    log.info("listening on %s:%s (jobs file: %s)", HOST, PORT, jobs_file)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
