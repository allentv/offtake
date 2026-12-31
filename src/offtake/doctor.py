"""``offtake doctor`` — one pass over the local setup (add-dev-proxy D8).

Each check is a small function returning a :class:`Check`; ``run_checks``
executes every one of them (no fail-fast) and ``exit_code`` maps the
aggregate onto the CLI's exit contract: ``0`` all pass, ``2`` any
configuration problem (config beats runtime regardless of order), ``1``
only when a check's own execution failed for a non-configuration reason.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Any, TextIO

from offtake import artifacts, devstate, jobspec, profiles

# These mirror cli's exit contract (cli.EXIT_OK / EXIT_DBT_FAIL / EXIT_CONFIG,
# kept untouched in cli.py). cli wires doctor into its parser, so importing
# cli here would be circular — the mapping lives alongside the checks instead.
EXIT_OK = 0
EXIT_RUNTIME = 1  # mirrors cli.EXIT_DBT_FAIL: a check's own execution failed
EXIT_CONFIG = 2  # mirrors cli.EXIT_CONFIG: a configuration problem

# The renderer runs with an explicit CI schema, mirroring the ci flow.
# Defined here (not imported from cli) for the same circularity reason.
CI_SCHEMA_ENV = "OFFTAKE_CI_SCHEMA"
DOCTOR_CI_SCHEMA = "offtake_ci_0"

DBT_VERSION_TIMEOUT_S = 60.0
NO_ENDPOINT_DETAIL = (
    "no stack endpoint could be resolved (set --endpoint or OFFTAKE_ENDPOINT, or run offtake dev up)"
)

# Injected transport: (method, url, payload=None) -> (status, parsed body);
# raises on transport failure (cli._http_json raises CiTransportError).
Http = Callable[..., tuple[int, Any]]
# Injected command runner: (argv, timeout) -> object with .returncode/.stdout.
RunCmd = Callable[..., Any]


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str  # human sentence; failing checks name the specifics
    category: str  # "config" | "runtime" — only meaningful when ok is False


def exit_code(checks: list[Check]) -> int:
    """Aggregate exit mapping: config (2) beats runtime (1); nothing failed → 0."""
    if any(not c.ok and c.category == "config" for c in checks):
        return EXIT_CONFIG
    if any(not c.ok for c in checks):
        return EXIT_RUNTIME
    return EXIT_OK


def run_checks(
    endpoint: str | None, *, project: Path, http: Http, run_cmd: RunCmd | None = None
) -> list[Check]:
    """Run all six checks in order (design D8), each independent of the rest."""
    run = run_cmd if run_cmd is not None else _default_run_cmd
    dbt_check, local_version = _check_dbt_present(run)
    return [
        dbt_check,
        _check_version_pin(endpoint, local_version, http),
        _check_profiles_render(),
        _check_job_spec(project),
        _check_device_grant(endpoint, http),
        _check_artifact_store(),
    ]


def run_doctor(
    endpoint: str | None,
    *,
    project: Path,
    http: Http,
    run_cmd: RunCmd | None = None,
    out: TextIO | None = None,
) -> int:
    """Print every check (pass and fail) one per line, then the exit code."""
    stream = sys.stdout if out is None else out
    checks = run_checks(endpoint, project=project, http=http, run_cmd=run_cmd)
    for check in checks:
        line = f"{'ok' if check.ok else 'FAIL':<6}{check.name} — {check.detail}"
        if not check.ok:
            line += f" ({check.category})"
        print(line, file=stream)
    return exit_code(checks)


# --- individual checks -----------------------------------------------------


def _default_run_cmd(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def _parse_dbt_version(stdout: str) -> tuple[str | None, str | None]:
    """``(component, version)`` from ``dbt --version --output json`` stdout.

    Accepts a list of ``{name, version}`` entries (the ``dbt-`` one wins), a
    dict with ``version``, else a semver on the raw output. Returns
    ``(None, reason)`` when nothing parseable is there.
    """
    try:
        data = json.loads(stdout) if stdout else None
    except ValueError:
        data = None
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict):
                name, version = entry.get("name"), entry.get("version")
                if isinstance(name, str) and name.startswith("dbt-") and version:
                    return name, str(version)
    elif isinstance(data, dict) and data.get("version"):
        return str(data.get("name") or "dbt"), str(data["version"])
    match = re.search(r"\d+\.\d+\.\d+", stdout)
    if match:
        return "dbt", match.group(0)
    return None, f"no semantic version in dbt output: {stdout[:200]!r}"


def _check_dbt_present(run_cmd: RunCmd) -> tuple[Check, str | None]:
    """(check, local version) — the version feeds check 2."""
    name = "dbt present"
    binary = which("dbt")
    if binary is None:
        return (
            Check(name, False, "dbt binary not found on PATH — install dbt (the stack ships dbt-oss)", "config"),
            None,
        )
    try:
        result = run_cmd(["dbt", "--version", "--output", "json"], DBT_VERSION_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — the injected runner may raise any execution error
        return Check(name, False, f"dbt --version could not run: {exc}", "config"), None
    stdout = result.stdout or ""
    if result.returncode != 0:
        reason = f": {stdout.strip().splitlines()[0]}" if stdout.strip() else ""
        return Check(name, False, f"dbt --version exited {result.returncode}{reason}", "config"), None
    component, version = _parse_dbt_version(stdout)
    if component is None:
        return Check(name, False, f"cannot determine the local dbt version — {version}", "config"), None
    return Check(name, True, f"{component} {version} ({binary})", "config"), version


def _check_version_pin(endpoint: str | None, local_version: str | None, http: Http) -> Check:
    name = "dbt version matches the stack pin"
    if endpoint is None:
        return Check(name, False, NO_ENDPOINT_DETAIL, "config")
    if local_version is None:
        return Check(name, False, "local dbt version unavailable — see the 'dbt present' check", "config")
    try:
        status, body = http("GET", f"{endpoint.rstrip('/')}/api/version")
    except Exception as exc:  # noqa: BLE001 — the injected transport may raise any transport error
        return Check(name, False, f"version endpoint unreachable: {exc}", "runtime")
    if status != 200:
        return Check(name, False, f"version endpoint answered HTTP {status}", "runtime")
    if not isinstance(body, dict):
        return Check(name, False, "version endpoint did not answer a JSON object", "runtime")
    pin = body.get("dbt_version")
    if not pin:
        return Check(name, False, "the stack reports no dbt version pin (set OFFTAKE_DBT_VERSION)", "config")
    if str(pin) != local_version:
        return Check(name, False, f"local {local_version} != stack pin {pin}", "config")
    return Check(name, True, f"local {local_version} matches stack pin {pin}", "config")


def _check_profiles_render() -> Check:
    name = "profiles render"
    saved = os.environ.get(CI_SCHEMA_ENV)
    os.environ[CI_SCHEMA_ENV] = DOCTOR_CI_SCHEMA
    try:
        outputs = {profiles.DEV_TARGET: profiles.render_target(profiles.DEV_TARGET)}
        profile = profiles.build_profile("offtake", profiles.DEV_TARGET, outputs)
        text = profiles.render(profile)
    except (profiles.ProfileError, ValueError, OSError) as exc:  # ProfileError subclasses ValueError
        return Check(name, False, f"profiles.yml render failed: {exc}", "config")
    finally:
        if saved is None:
            os.environ.pop(CI_SCHEMA_ENV, None)
        else:
            os.environ[CI_SCHEMA_ENV] = saved
    if not text.strip():
        return Check(name, False, "profiles.yml render produced empty output", "config")
    return Check(name, True, f"profiles.yml renders with {CI_SCHEMA_ENV}={DOCTOR_CI_SCHEMA}", "config")


def _check_job_spec(project: Path) -> Check:
    name = "job spec parses"
    path = project / "offtake.jobs.yml"
    try:
        spec = jobspec.load_job_spec(path)
    except (jobspec.JobSpecError, OSError) as exc:
        return Check(name, False, f"{path}: {exc}", "config")
    return Check(name, True, f"{path} — {len(spec.jobs)} job(s) parsed", "config")


def _check_device_grant(endpoint: str | None, http: Http) -> Check:
    name = "device grant"
    identity = devstate.load_identity()
    if identity is None:
        return Check(name, False, "no device identity — run offtake dev login", "config")
    if endpoint is None:
        return Check(name, False, NO_ENDPOINT_DETAIL, "config")
    subject = identity.get("subject") or "unknown"
    try:
        status, _body = http("GET", f"{endpoint.rstrip('/')}/api/jobs")
    except Exception as exc:  # noqa: BLE001 — same injected-transport contract as the version probe
        return Check(name, False, f"stack unreachable while verifying the grant: {exc}", "runtime")
    if status == 200:
        return Check(name, True, f"grant accepted by the stack (subject '{subject}')", "config")
    if status == 403:
        return Check(
            name,
            True,
            f"grant accepted by the stack (subject '{subject}') — the signature passed "
            "but this role lacks permission for the guarded route",
            "config",
        )
    if status == 401:
        return Check(
            name,
            False,
            "the stack rejected the device grant (unknown or revoked) — run offtake dev login again",
            "config",
        )
    if 400 <= status < 500:
        return Check(name, False, f"unexpected client answer HTTP {status} while verifying the grant", "runtime")
    return Check(name, False, f"stack error HTTP {status} while verifying the grant", "runtime")


def _check_artifact_store() -> Check:
    name = "artifact store reachable"
    root = artifacts.artifacts_root()
    if artifacts.is_s3_uri(root):
        bucket, _prefix = artifacts.s3_split(root)
        try:
            client = artifacts._s3_client()
            client.head_bucket(Bucket=bucket)
        except Exception as exc:  # noqa: BLE001 — any client/network failure means "store unreachable"
            return Check(name, False, f"artifact store unreachable: {exc}", "config")
        return Check(name, True, f"s3://{bucket} is reachable", "config")
    path = Path(root)
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".offtake-doctor-probe-"):
            pass
    except OSError as exc:
        return Check(name, False, f"artifact store unreachable at {path}: {exc}", "config")
    return Check(name, True, f"local artifact store {path} is writable", "config")
