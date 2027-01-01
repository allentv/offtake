"""dbt Cloud jobs importer: input loaders, mapping entry point, serialization.

Public surface (the pinned contract the CLI layer codes against):

- ``DbtCloudImportError`` — configuration/input error; CLI maps it to exit 2
- ``load_jobs_file`` / ``fetch_jobs`` — input loaders producing the same
  validated structure, so mapping behavior cannot fork between paths (D3)
- ``map_jobs`` — deterministic mapping to ``(document, ordered warnings)``
- ``dump_document`` / ``format_warning`` — byte-stable YAML + warning text (D5/D6)
- ``attribute_classes`` — mapped/ignored/warned attribute introspection

The ``--force`` merge and atomic write compose ``dump_document`` in the CLI
layer; this module never touches the filesystem beyond reading input.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import yaml

from offtake.dbtcloud_import_map import (
    IGNORED_METADATA,
    MAPPED_ATTRIBUTES,
    OUT_SKIPPED,
    WARNED_ATTRIBUTES,
    _map_one,
)

CLOUD_BASE_URL = "https://cloud.getdbt.com"
_FETCH_TIMEOUT_S = 30


class DbtCloudImportError(Exception):
    """A dbt Cloud export/API input is invalid. Maps to CLI exit code 2."""


def _validate_jobs(payload: object, source: str) -> list[dict]:
    """Shape-check an export envelope: non-empty jobs array, unique names."""
    if not isinstance(payload, dict):
        raise DbtCloudImportError(f"{source}: expected a JSON object with a 'jobs' array")
    if "jobs" not in payload:
        raise DbtCloudImportError(f"{source}: missing a 'jobs' array")
    jobs = payload["jobs"]
    if not isinstance(jobs, list):
        raise DbtCloudImportError(f"{source}: 'jobs' must be an array")
    if not jobs:
        raise DbtCloudImportError(f"{source}: 'jobs' is empty")
    seen: set[str] = set()
    for i, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise DbtCloudImportError(f"{source}: jobs[{i}] must be an object")
        name = job.get("name")
        if not isinstance(name, str) or not name.strip():
            raise DbtCloudImportError(f"{source}: jobs[{i}] is missing a non-empty 'name'")
        if name in seen:
            raise DbtCloudImportError(f"{source}: duplicate job name {name!r}")
        seen.add(name)
    return jobs


def load_jobs_file(path: str) -> list[dict]:
    """Read and shape-validate a dbt Cloud jobs export file."""
    try:
        text = Path(path).read_text()
    except OSError as e:
        raise DbtCloudImportError(f"cannot read {path}: {e}") from None
    try:
        payload = json.loads(text)
    except ValueError as e:
        raise DbtCloudImportError(f"{path} is not valid JSON: {e}") from None
    return _validate_jobs(payload, path)


def fetch_jobs(
    token: str, project_id: str, base_url: str = CLOUD_BASE_URL
) -> list[dict]:
    """GET the project's job list from the dbt Cloud Public API (v4).

    stdlib urllib only; every failure (HTTP status, network, response shape)
    raises DbtCloudImportError. Messages never include the token or URL.
    """
    url = f"{base_url.rstrip('/')}/api/v4/projects/{project_id}/jobs/"
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        response = urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_S)
    except urllib.error.HTTPError as e:
        raise DbtCloudImportError(f"dbt Cloud API request failed: HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise DbtCloudImportError(f"dbt Cloud API request failed: {e.reason}") from None
    try:
        body = response.read()
    finally:
        response.close()
    try:
        payload = json.loads(body)
    except ValueError as e:
        raise DbtCloudImportError(f"dbt Cloud API returned invalid JSON: {e}") from None
    if isinstance(payload, dict) and "jobs" not in payload and "data" in payload:
        payload = {"jobs": payload["data"]}  # v4 wraps the list under `data`
    return _validate_jobs(payload, "dbt Cloud API response")


def map_jobs(jobs: list[dict], project_name: str) -> tuple[dict, list[tuple[str, str, str]]]:
    """Map validated jobs to an ordered document plus stable ordered warnings.

    Warning order: input job order, then registry order within a job, then
    unrecognized keys in input order, then per-job derived warnings (D5).
    """
    if not isinstance(project_name, str) or not project_name.strip():
        raise DbtCloudImportError("project name must be a non-empty string")
    document: dict = {"version": 1, "project": project_name, "jobs": []}
    warnings: list[tuple[str, str, str]] = []
    for i, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise DbtCloudImportError(f"job at index {i} must be an object")
        name = job.get("name")
        if not isinstance(name, str) or not name.strip():
            raise DbtCloudImportError(f"job at index {i} is missing a non-empty 'name'")
        if job.get("state") == 2:
            warnings.append((name, "state", OUT_SKIPPED))
            continue
        out, job_warnings = _map_one(job)
        document["jobs"].append(out)
        warnings.extend(job_warnings)
    return document, warnings


def dump_document(document: dict) -> str:
    """Serialize the mapped document byte-stably (D6)."""
    return yaml.safe_dump(document, sort_keys=False, default_flow_style=False) + "\n"


def format_warning(job: str, attribute: str, outcome: str) -> str:
    """Exact warning line (D5); the CLI prints it to stderr."""
    return f"offtake: warning: job '{job}': {attribute}: {outcome}"


def attribute_classes() -> dict[str, list[str]]:
    """Mapped/ignored/warned attribute names, registry order within each.

    ``warned`` entry ``triggers.*`` is a glob: every ``triggers`` key other
    than ``schedule`` warns (fnmatch to check coverage).
    """
    return {
        "mapped": list(MAPPED_ATTRIBUTES),
        "ignored": sorted(IGNORED_METADATA),
        "warned": list(WARNED_ATTRIBUTES),
    }
