"""Control-plane JSON API (add-control-plane-ui, design D1/D3).

Stdlib-only ``ThreadingHTTPServer`` serving the data behind the
control-plane screens. Routing lives in :func:`route_request` — a pure
function tested in-process without binding a socket — and ``ApiHandler``
adapts it to HTTP, returning a JSON error envelope for every failure path.
"""

from __future__ import annotations

import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from .jobspec import Job, JobSpecError, load_job_spec

log = logging.getLogger(__name__)

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
JOBS_FILE_NAME = "offtake.jobs.yml"
HOST = "0.0.0.0"
PORT = 8081

# Environment labels (design D3): job-spec validation guarantees
# target 'prod' <=> apply: true, so the target alone decides the label.
PROD_LABEL = "Production"
NONPROD_LABEL = "Dev/CI"

Json = dict[str, Any]

# Paths that exist but may reject the request method (→ 405, not 404).
_KNOWN_PATHS = frozenset({"/api/health", "/api/jobs"})


def default_jobs_file() -> Path:
    return Path(os.environ.get(PROJECT_DIR_ENV, ".")) / JOBS_FILE_NAME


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


def _error(status: int, code: str, message: str) -> tuple[int, Json]:
    return status, {"error": {"code": code, "message": message}}


def route_request(method: str, target: str, *, jobs_file: Path | None = None) -> tuple[int, Json]:
    """Route one request to its (status, JSON payload). No I/O beyond job-spec loading."""
    path = urlsplit(target).path

    if path == "/api/health" and method == "GET":
        return 200, {"status": "ok"}

    if path == "/api/jobs" and method == "GET":
        try:
            spec = load_job_spec(jobs_file or default_jobs_file())
        except (JobSpecError, OSError) as exc:
            log.warning("job spec unavailable: %s", exc)
            return _error(500, "internal_error", f"job spec unavailable: {exc}")
        return 200, {"jobs": [job_payload(job) for job in spec.jobs]}

    if path in _KNOWN_PATHS:
        return _error(405, "method_not_allowed", f"{method} not allowed for {path}")
    return _error(404, "not_found", f"no route for {method} {path}")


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
