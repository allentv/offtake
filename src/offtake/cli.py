"""Offtake CLI — the CI and orchestrator entrypoint (MVP-SCOPE §6.2).

Exit-code contract (documented in docs/job-spec.md and README):
    0  pass
    1  dbt test/build failure
    2  configuration or parse error (including missing dbt binary)
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from offtake import (
    __version__,
    artifacts,
    audit,
    credentials,
    deviceauth,
    devlogin,
    devstate,
    doctor,
    lineage,
    profiles,
    proxy,
    report,
)

EXIT_OK = 0
EXIT_DBT_FAIL = 1
EXIT_CONFIG = 2

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
TARGET_ENV = "OFFTAKE_TARGET"
STATE_DIR_ENV = "OFFTAKE_STATE_DIR"
PROFILES_DIR_ENV = "OFFTAKE_PROFILES_DIR"
CI_SCHEMA_ENV = "OFFTAKE_CI_SCHEMA"
TOKEN_ENV = "OFFTAKE_TOKEN"
API_URL_ENV = "OFFTAKE_API_URL"
DEFAULT_API_URL = "http://localhost:8080"

# Execution modes / delegated transport (add-ci-runner-topology, design D5).
TOPOLOGY_PROBE_TIMEOUT_S = 2.0  # the auto rule's single bounded probe
API_TIMEOUT_S = 10.0
CI_POLL_INTERVAL_S = 2.0
CI_POLL_MAX_CONSECUTIVE_FAILURES = 3
CI_RUN_STATUSES = frozenset({"queued", "running", "passed", "failed", "error"})
CI_TERMINAL_EXIT = {"passed": EXIT_OK, "failed": EXIT_DBT_FAIL, "error": EXIT_CONFIG}

# Source-archive exclusions when packing for delegation (design D3).
SOURCE_EXCLUDED_DIRS = frozenset({".git", "target", "logs", "dbt_packages", "dbt_modules", "__pycache__", ".venv"})
SOURCE_EXCLUDED_SUFFIXES = (".duckdb",)


def ci_schema_name(pr: int) -> str:
    """Ephemeral per-PR schema, mirroring dbt Cloud's `dbt_cloud_pr_<job>_<pr>`."""
    return f"offtake_ci_{pr}"


def _run_dbt(args: list[str], cwd: Path) -> int | None:
    """Run dbt; returns its exit code, or None if the executable is missing."""
    try:
        return subprocess.run(["dbt", *args], cwd=cwd, check=False).returncode
    except FileNotFoundError:
        print("offtake: 'dbt' executable not found on PATH", file=sys.stderr)
        return None


def _common(args: argparse.Namespace) -> list[str]:
    # cwd is already the project dir, so project/profiles dirs are passed as
    # absolute paths — a relative path here would resolve twice (regression
    # caught by the missing-dbt smoke test).
    project = Path(args.project).resolve()
    profiles = Path(args.profiles_dir).resolve() if args.profiles_dir else project
    cmd = ["--project-dir", str(project), "--profiles-dir", str(profiles)]
    if args.target:
        cmd += ["--target", args.target]
    return cmd


def _project_identity(project_dir: Path) -> str:
    """Stable artifact key: the dbt project name, not the directory name.

    The same project is mounted at different paths inside containers
    (examples/sample_project on the host, /workspace/project in the runner),
    so directory names cannot key the artifact store.
    """
    try:
        raw = yaml.safe_load((project_dir / "dbt_project.yml").read_text())
        name = raw.get("name") if isinstance(raw, dict) else None
        if isinstance(name, str) and name.strip():
            return name.strip()
    except (OSError, yaml.YAMLError, AttributeError):
        pass
    return project_dir.name


def _state_dir(args: argparse.Namespace) -> Path | str:
    """Prod-state location: a local dir, or an s3:// prefix (kept as str).

    Local paths are made absolute here: dbt runs with ``cwd=<project>``
    (``_run_dbt``), so a relative ``--state`` would resolve inside the
    project directory instead of the invoking shell's cwd — the same double
    -resolution class of bug ``_common``'s comment warns about.
    """
    if args.state_dir:
        raw = str(args.state_dir)
        return raw if artifacts.is_s3_uri(raw) else Path(raw).absolute()
    root = artifacts.artifacts_root()
    project = _project_identity(Path(args.project).resolve())
    if artifacts.is_s3_uri(root):
        return artifacts.s3_artifact_prefix(root, project, "prod")
    return artifacts.artifact_dir(root, project, "prod").absolute()


def _prepare(args: argparse.Namespace) -> int:
    """deps + parse; any failure is a configuration/parse error (exit 2)."""
    for dbt_args in (["deps"], ["parse"]):
        rc = _run_dbt([*dbt_args, *_common(args)], cwd=args.project)
        if rc != 0:
            return EXIT_CONFIG
    return EXIT_OK


def cmd_ci_prepare(args: argparse.Namespace) -> int:
    return _prepare(args)


def _ci_build_local(args: argparse.Namespace) -> int:
    """State-based build against persisted prod artifacts when available.

    ``state_dir`` may be an s3:// prefix — the manifest is fetched into a
    temp dir first; a missing object degrades to a full build (warning),
    while store connectivity problems are hard errors (exit 2).
    ``--via api`` resolves the prod manifest through the artifact endpoint
    instead: 404 degrades the same way, any other failure exits 2 before
    dbt runs (design D6).
    """
    if args.via == "api" and not args.state_dir:
        rc, state_dir, has_state = _fetch_state_via_api(args)
        if rc != EXIT_OK:
            return rc
    else:
        state_dir = _state_dir(args)
        if isinstance(state_dir, str):  # s3-backed store
            tmp = Path(tempfile.mkdtemp(prefix="offtake-state-"))
            try:
                has_state = artifacts.fetch_manifest(state_dir, tmp)
            except artifacts.ArtifactStoreError as e:
                print(f"offtake: {e}", file=sys.stderr)
                return EXIT_CONFIG
            state_dir = tmp
        else:
            has_state = (state_dir / "manifest.json").exists()

    cmd = ["build", "--write-catalog", *_common(args)]
    select = args.select
    if has_state:
        cmd += ["--defer", "--state", str(state_dir)]
        select = select or "state:modified+"
        # Record dbt's own state diff for the blast-radius overlay (D1);
        # best-effort — a failure only loses the overlay, never the build.
        lineage.record_selection(
            Path(args.project).resolve(),
            Path(state_dir),
            profiles_dir=Path(args.profiles_dir).resolve() if args.profiles_dir else None,
            target=args.target,
        )
    else:
        # Full build records nothing (spec): clear a leftover selection from
        # an earlier state-based run — target/ is shared across runs.
        (Path(args.project) / "target" / lineage.SELECTION_FILE).unlink(missing_ok=True)
        if not select:
            print(
                f"offtake: no prod manifest at {state_dir} — state comparison "
                "unavailable, building all models",
                file=sys.stderr,
            )

    if select:
        cmd += ["--select", select]
    if args.full_refresh:
        cmd.append("--full-refresh")

    rc = _run_dbt(cmd, cwd=args.project)
    if rc is None:
        return EXIT_CONFIG
    if rc != 0:
        return EXIT_DBT_FAIL
    return _persist_dev_artifacts(args)


def _persist_dev_artifacts(args: argparse.Namespace) -> int:
    """Persist a dev-identified build's artifacts under ``<root>/<project>/dev-<user>`` (D7).

    No identity → no-op: CI and prod keys are untouched — prod state stays a
    publish-time concern (``offtake artifacts push``), as before.
    """
    env = artifacts.dev_environment()
    if env is None:
        return EXIT_OK
    project = _project_identity(Path(args.project).resolve())
    try:
        stored = artifacts.store_run_artifacts(
            Path(args.project) / "target", artifacts.artifacts_root(), project, env
        )
    except artifacts.ArtifactStoreError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    for location in stored:
        print(f"offtake: stored {location}", file=sys.stderr)
    return EXIT_OK


def _ci_run_local(args: argparse.Namespace) -> int:
    """dbt Cloud CI job replica: lint -> deps/parse -> state build in the PR schema.

    The schema is isolated per PR (OFFTAKE_CI_SCHEMA, consumed by profiles.yml),
    so runs for different PRs are concurrent-safe — same as Cloud.
    """
    schema = ci_schema_name(args.pr)
    os.environ[CI_SCHEMA_ENV] = schema  # inherited by every dbt subprocess
    print(f"offtake: CI run for PR #{args.pr} -> schema {schema}", file=sys.stderr)

    if not args.skip_lint:
        rc = _run_dbt(["lint", *_common(args)], cwd=args.project)
        if rc is None:
            return EXIT_CONFIG
        if rc != 0:
            return EXIT_DBT_FAIL

    rc = _prepare(args)
    if rc != EXIT_OK:
        return rc
    return _ci_build_local(args)


# --- execution modes: `--execution local|delegated|auto` (spec, design D5/D3) ---


class CiTransportError(Exception):
    """A stack HTTP call never completed; the message is printed and the command exits 2."""


def _is_timeout(exc: BaseException | None) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, TimeoutError):
            return True
        reason = getattr(seen, "reason", None)
        seen = reason if isinstance(reason, BaseException) else None
    return False


def _transport_detail(exc: BaseException, timeout: float) -> str:
    if _is_timeout(exc):
        return f"timed out after {timeout:g}s"
    return str(exc) or exc.__class__.__name__


def _failure_detail(status: int, payload: Any) -> str:
    """HTTP status plus the uniform error envelope's message, when the body carries one."""
    message = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            message = error["message"]
    return f"HTTP {status}: {message}" if message else f"HTTP {status}"


def _http_json(method: str, url: str, payload: Any | None = None, timeout: float = API_TIMEOUT_S) -> tuple[int, Any]:
    """One JSON round-trip: ``(status, parsed body or None)``.

    Non-2xx answers come back as statuses (the caller reads the envelope);
    only a request that never completed raises :class:`CiTransportError`.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = _stack_headers(method, url, data)
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read()
        except OSError:
            raw = b""
    except (urllib.error.URLError, OSError) as exc:
        raise CiTransportError(f"{method} {url} failed: {_transport_detail(exc, timeout)}") from None
    if status == 401 and deviceauth.DEVICE_AUTH_HEADER in headers:
        # add-dev-proxy spec ("a rejected identity triggers the re-login flow"):
        # the 401 envelope itself reaches the caller for its own message and
        # exit-2 mapping; the instruction is relayed here, once, and nothing
        # is ever retried with cached credentials.
        print(
            "offtake: the stack rejected this device's grant (401) — run `offtake dev login` to re-register it",
            file=sys.stderr,
        )
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return status, parsed


def probe_topology(api_base: str) -> tuple[bool, str]:
    """The auto rule: one bounded ``GET /api/ci/topology`` attempt (design D5).

    Returns ``(ready, deciding_condition)`` — ready iff the probe answers
    HTTP 200 with both readiness flags true. The decision reads only this
    response: CI-vendor identity never enters it (spec: vendor invisibility).
    """
    url = f"{api_base.rstrip('/')}/api/ci/topology"
    request_headers = _stack_headers("GET", url)
    request = urllib.request.Request(url, headers=request_headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=TOPOLOGY_PROBE_TIMEOUT_S) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read()
    except urllib.error.HTTPError as exc:
        return False, f"probe got HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        if _is_timeout(exc):
            return False, f"probe timed out after {TOPOLOGY_PROBE_TIMEOUT_S:g}s"
        return False, f"stack unreachable ({_transport_detail(exc, TOPOLOGY_PROBE_TIMEOUT_S)})"
    if status == 401 and deviceauth.DEVICE_AUTH_HEADER in request_headers:
        # A rejected grant is a configuration dead-end for stack-backed modes:
        # surface the re-login instruction instead of a bare status.
        return False, "device grant rejected (HTTP 401) — run `offtake dev login`"
    if status != 200:
        return False, f"probe got HTTP {status}"
    try:
        data = json.loads(raw)
    except ValueError:
        return False, "probe body was not JSON"
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("runner_available"), bool)
        or not isinstance(data.get("warehouse_reachable"), bool)
    ):
        return False, "probe body missing readiness fields"
    if not data["runner_available"]:
        return False, "runner unavailable"
    if not data["warehouse_reachable"]:
        return False, "warehouse unreachable"
    return True, "runner available and warehouse reachable"


def _pack_source(project: Path) -> tuple[str, str]:
    """Deterministic tar.gz of the project with the D3 exclusion set → ``(base64, sha256)``.

    ``dbt deps`` re-runs server-side and compiled output must not leak
    between origins, so build/cache dirs, VCS, venvs, and ``*.duckdb``
    never leave the invoking runner.
    """
    members: list[Path] = []
    for root, dirs, files in os.walk(project):
        dirs[:] = [name for name in sorted(dirs) if name not in SOURCE_EXCLUDED_DIRS]
        for name in sorted(files):
            if name.endswith(SOURCE_EXCLUDED_SUFFIXES):
                continue
            path = Path(root) / name
            if path.is_file():
                members.append(path)
    members.sort(key=lambda path: path.relative_to(project).as_posix())
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w") as tar:
        for path in members:
            stat = path.stat()
            info = tarfile.TarInfo(path.relative_to(project).as_posix())
            info.size = stat.st_size
            info.mtime = 0  # deterministic archive: no timestamps, owners, or modes vary
            info.mode = 0o755 if stat.st_mode & 0o111 else 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with path.open("rb") as handle:
                tar.addfile(info, handle)
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode="wb", mtime=0) as gz:
        gz.write(tar_buffer.getvalue())
    blob = archive.getvalue()
    return base64.b64encode(blob).decode("ascii"), hashlib.sha256(blob).hexdigest()


def _write_ci_run_record(args: argparse.Namespace, command: str, run_id: str, pr: int, status: str, exit_code: int) -> None:
    """Persist ``target/ci-run.json`` — the wrapper's hand-off into ``ci report --run`` (design D7).

    Written only after a delegated run reached a terminal state through the
    API; local runs never write it (spec: CLI persists the delegated record).
    """
    target = Path(args.project) / "target"
    path = target / "ci-run.json"
    record = {"v": 1, "run_id": run_id, "pr": pr, "command": command, "status": status, "exit_code": exit_code}
    try:
        target.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        print(f"offtake: could not write {path}: {e}", file=sys.stderr)
        return
    print(f"offtake: wrote {path}", file=sys.stderr)


def _poll_delegated(args: argparse.Namespace, command: str, run_id: str, pr: int, base: str) -> int:
    """Poll the run to a terminal state; bounded transient failures → exit 2 (spec)."""
    url = f"{base}/api/ci/runs/{run_id}"
    failures = 0
    while True:
        try:
            status, state = _http_json("GET", url)
        except CiTransportError as e:
            reason = str(e)
        else:
            if 200 <= status < 300 and isinstance(state, dict) and state.get("status") in CI_RUN_STATUSES:
                failures = 0
                current = state["status"]
                if current in ("queued", "running"):
                    time.sleep(CI_POLL_INTERVAL_S)
                    continue
                exit_code = state.get("exit_code")
                if not isinstance(exit_code, int):
                    exit_code = CI_TERMINAL_EXIT[current]
                _write_ci_run_record(args, command, run_id, pr, current, exit_code)
                print(f"offtake: delegated run {run_id} -> {current} (exit {exit_code})", file=sys.stderr)
                return exit_code
            reason = f"poll {url} answered {_failure_detail(status, state)}"
        failures += 1
        print(
            f"offtake: transient poll failure {failures}/{CI_POLL_MAX_CONSECUTIVE_FAILURES}: {reason}",
            file=sys.stderr,
        )
        if failures >= CI_POLL_MAX_CONSECUTIVE_FAILURES:
            print(f"offtake: giving up on delegated run {run_id} after {failures} consecutive poll failures",
                  file=sys.stderr)
            return EXIT_CONFIG
        time.sleep(CI_POLL_INTERVAL_S)


def _ci_delegated(args: argparse.Namespace, command: str) -> int:
    """Create the run in the stack and poll it home — no local fallback (spec)."""
    pr = args.pr if args.pr is not None else _pr_from_env_schema()
    if pr is None:
        print(
            f"offtake: delegated {command} needs a PR number (--pr or env {CI_SCHEMA_ENV})",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    project = Path(args.project).resolve()
    try:
        archive, digest = _pack_source(project)
    except OSError as e:
        print(f"offtake: could not pack {project}: {e}", file=sys.stderr)
        return EXIT_CONFIG
    payload: dict[str, Any] = {
        "v": 1,
        "pr": pr,
        "command": command,
        "source": {"data": archive, "sha256": digest},
    }
    if args.select:
        payload["select"] = args.select
    if args.full_refresh:
        payload["full_refresh"] = True
    if command == "run":
        payload["skip_lint"] = bool(args.skip_lint)
    base = args.api_url.rstrip("/")
    try:
        status, created = _http_json("POST", f"{base}/api/ci/runs", payload)
    except CiTransportError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    run_id = created.get("run_id") if isinstance(created, dict) else None
    if not 200 <= status < 300:
        print(f"offtake: could not create delegated run: {_failure_detail(status, created)}", file=sys.stderr)
        return EXIT_CONFIG
    if not isinstance(run_id, str):
        print("offtake: could not create delegated run: response carried no run id", file=sys.stderr)
        return EXIT_CONFIG
    print(f"offtake: delegated {command} {run_id} created on {base}", file=sys.stderr)
    return _poll_delegated(args, command, run_id, pr, base)


def _dispatch_execution(args: argparse.Namespace, command: str) -> int:
    """Resolve ``--execution``: local runs untouched, everything else through one probe.

    ``local`` must never contact the stack (the worker calls it verbatim);
    ``delegated`` exits 2 on an unready stack or a failed create, with no
    fallback to local execution after the decision.
    """
    if args.execution == "local":
        return _ci_run_local(args) if command == "run" else _ci_build_local(args)
    ready, condition = probe_topology(args.api_url)
    if args.execution == "delegated":
        if not ready:
            print(f"offtake: --execution delegated: stack not ready ({condition})", file=sys.stderr)
            return EXIT_CONFIG
        return _ci_delegated(args, command)
    if ready:
        print(f"offtake: auto -> delegated ({condition})", file=sys.stderr)
        return _ci_delegated(args, command)
    print(f"offtake: auto -> local ({condition})", file=sys.stderr)
    return _ci_run_local(args) if command == "run" else _ci_build_local(args)


def cmd_ci_run(args: argparse.Namespace) -> int:
    """``offtake ci run`` — dispatch on --execution, then the Cloud replica contract."""
    return _dispatch_execution(args, "run")


def cmd_ci_build(args: argparse.Namespace) -> int:
    """``offtake ci build`` — dispatch on --execution, then the state-based build."""
    return _dispatch_execution(args, "build")


def cmd_ci_cleanup(args: argparse.Namespace) -> int:
    """Drop the ephemeral PR schema (idempotent; run on merge/close).

    Requires the project to define the `offtake_drop_ci_schema` macro —
    see docs/ci.md; the sample project ships it.
    """
    schema = ci_schema_name(args.pr)
    rc = _run_dbt(
        [
            "run-operation",
            "offtake_drop_ci_schema",
            "--args",
            f"schema_name: {schema}",  # dbt v2 --args wants YAML: 'key: value'
            *_common(args),
        ],
        cwd=args.project,
    )
    if rc is None:
        return EXIT_CONFIG
    if rc != 0:
        print(
            "offtake: cleanup failed — does the project define the "
            "offtake_drop_ci_schema macro? (docs/ci.md)",
            file=sys.stderr,
        )
        return EXIT_DBT_FAIL
    print(f"offtake: dropped schema {schema} (idempotent if already gone)", file=sys.stderr)
    return EXIT_OK


def cmd_ci_report(args: argparse.Namespace) -> int:
    """``offtake ci report`` — render the CI report (design D7, task 1.3).

    Exit 0 whenever the report is produced, whatever its verdict; exit 2
    when an input is missing or unparseable, naming the input on stderr.
    """
    if args.from_dir is not None:
        from_dir: Path | None = Path(args.from_dir)
    elif args.run_id is not None:
        from_dir = None
    else:
        from_dir = Path("target")
    pr = args.pr if args.pr is not None else _pr_from_env_schema()
    try:
        doc = report.load_report(
            from_dir=from_dir,
            run_id=args.run_id,
            api_base=args.api_url,
            project=_project_identity(Path(args.project).resolve()),
            pr=pr,
        )
    except report.ReportError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    if args.format == "markdown":
        print(report.render_markdown(doc))
    else:
        print(json.dumps(doc, indent=2))
    return EXIT_OK


def cmd_ci_worker(args: argparse.Namespace) -> int:
    """``offtake ci worker`` — the runner's pull loop over queued CI runs (design D1).

    Deferred import: worker.py drives this CLI in-process (parity by
    construction), so it must not load on every ordinary invocation.
    """
    from offtake import worker

    return worker.main(args)


def cmd_artifacts_ensure(args: argparse.Namespace) -> int:
    """Create the artifact bucket if missing (stack bootstrap; idempotent)."""
    root = str(args.to or artifacts.artifacts_root())
    if not artifacts.is_s3_uri(root):
        print(
            "offtake: artifacts ensure requires an s3:// destination "
            "(--to or OFFTAKE_ARTIFACTS_ROOT)",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    bucket, _ = artifacts.s3_split(root)
    try:
        artifacts.ensure_bucket(bucket)
    except artifacts.ArtifactStoreError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"offtake: bucket s3://{bucket} ready", file=sys.stderr)
    return EXIT_OK


def _fetch_state_via_api(args: argparse.Namespace) -> tuple[int, Path, bool]:
    """``ci run|build --via api``: GET the prod manifest into a temp dir (design D6).

    Returns ``(exit_code, state_dir, has_state)`` — 404 degrades to no state
    (the existing full-build warning path); any other failure or transport
    error is exit 2 raised before dbt runs.
    """
    base = args.api_url.rstrip("/")
    project = _project_identity(Path(args.project).resolve())
    url = f"{base}/api/artifacts/{project}/prod/manifest.json"
    dest = Path(tempfile.mkdtemp(prefix="offtake-state-"))
    try:
        status, data = _http_json("GET", url)
    except CiTransportError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG, dest, False
    if status == 404:
        return EXIT_OK, dest, False
    if not 200 <= status < 300 or not isinstance(data, dict):
        print(f"offtake: state fetch failed ({url}): {_failure_detail(status, data)}", file=sys.stderr)
        return EXIT_CONFIG, dest, False
    (dest / "manifest.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return EXIT_OK, dest, True


def _push_via_api(args: argparse.Namespace) -> int:
    """``artifacts push --via api`` — one POST per artifact, manifest first (design D6)."""
    target = Path(args.project) / "target"
    if not (target / "manifest.json").exists():
        print(f"offtake: no manifest.json in {target} — run a dbt build first", file=sys.stderr)
        return EXIT_CONFIG
    base = args.api_url.rstrip("/")
    project = _project_identity(Path(args.project).resolve())
    env = args.env if args.env is not None else artifacts.environment_key()
    for name in artifacts._ARTIFACT_FILES:  # the same set the store transport uploads
        src = target / name
        if not src.exists():
            continue
        try:
            payload = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"offtake: {src} is not readable JSON: {e}", file=sys.stderr)
            return EXIT_CONFIG
        url = f"{base}/api/artifacts/{project}/{env}/{name}"
        try:
            status, data = _http_json("POST", url, payload)
        except CiTransportError as e:
            print(f"offtake: {e}", file=sys.stderr)
            return EXIT_CONFIG
        if not 200 <= status < 300:
            print(f"offtake: push of {name} failed: {_failure_detail(status, data)}", file=sys.stderr)
            return EXIT_CONFIG
        print(f"offtake: uploaded {url}", file=sys.stderr)
    return EXIT_OK


def cmd_artifacts_push(args: argparse.Namespace) -> int:
    """Upload target/ artifacts to the s3 store (prod runs publish state).

    ``--env`` defaults to ``dev-<user>`` under ``OFFTAKE_DEV_USER`` and to
    ``prod`` otherwise — CI/prod keys are unchanged without an identity.
    ``--via api`` passes the same files through the artifact endpoint instead.
    """
    if args.via == "api":
        return _push_via_api(args)
    root = str(args.to or artifacts.artifacts_root())
    if not artifacts.is_s3_uri(root):
        print(
            "offtake: artifacts push requires an s3:// destination "
            "(--to or OFFTAKE_ARTIFACTS_ROOT)",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    project = Path(args.project).resolve()
    env = args.env if args.env is not None else artifacts.environment_key()
    prefix = artifacts.s3_artifact_prefix(root, _project_identity(project), env)
    try:
        keys = artifacts.upload_artifacts(project / "target", prefix)
    except artifacts.ArtifactStoreError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    for key in keys:
        print(f"offtake: uploaded {key}", file=sys.stderr)
    return EXIT_OK


def _seed_via_api(args: argparse.Namespace) -> int:
    """``artifacts seed-state --via api`` — GET first keeps the no-silent-replace rule (D6)."""
    base = args.api_url.rstrip("/")
    project = _project_identity(Path(args.project).resolve())
    url = f"{base}/api/artifacts/{project}/{args.env}/manifest.json"
    try:
        status, existing = _http_json("GET", url)
    except CiTransportError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    if status == 404:
        pass  # absent — seeding proceeds
    elif 200 <= status < 300:
        if not args.force:
            print(f"offtake: {url} already exists — pass --force to replace it", file=sys.stderr)
            return EXIT_CONFIG
    else:
        print(f"offtake: state lookup failed ({url}): {_failure_detail(status, existing)}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        raw = args.file.read_bytes()
    except OSError as e:
        print(f"offtake: cannot read {args.file}: {e}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        payload = json.loads(raw)
    except ValueError as e:
        print(f"offtake: {args.file} is not a dbt manifest: invalid JSON ({e})", file=sys.stderr)
        return EXIT_CONFIG
    if not isinstance(payload, dict):
        print(f"offtake: {args.file} is not a dbt manifest: expected a JSON object", file=sys.stderr)
        return EXIT_CONFIG
    try:
        status, data = _http_json("POST", url, payload)
    except CiTransportError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    if not 200 <= status < 300:
        print(f"offtake: seed failed: {_failure_detail(status, data)}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"offtake: seeded {url}", file=sys.stderr)
    return EXIT_OK


def cmd_artifacts_seed_state(args: argparse.Namespace) -> int:
    """Bootstrap an environment's state from an external manifest.json.

    Validation, project-name matching, and overwrite refusal live in
    ``artifacts.seed_manifest`` (store) or the endpoint's envelope
    (``--via api``); every failure is a configuration error (exit 2).
    Seeding never runs dbt — it only makes state comparison available to
    the existing consumers.
    """
    if args.via == "api":
        return _seed_via_api(args)
    root = artifacts.artifacts_root()
    project = _project_identity(Path(args.project).resolve())
    try:
        written = artifacts.seed_manifest(args.file, root, project, args.env, force=args.force)
    except artifacts.ArtifactStoreError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"offtake: seeded {written}", file=sys.stderr)
    return EXIT_OK


def cmd_docs_build(args: argparse.Namespace) -> int:
    """Regenerate the docs site from the current branch.

    dbt's docs generate rewrites ``target/run_results.json`` with an empty
    compile result; the run-finalization snapshot (design D4) must still see
    the build's results, so the file is saved around the docs run and
    restored on every exit path.
    """
    results = Path(args.project) / "target" / "run_results.json"
    saved = results.read_bytes() if results.is_file() else None
    try:
        rc = _run_dbt(["docs", "generate", *_common(args)], cwd=args.project)
    finally:
        if saved is not None:
            results.write_bytes(saved)
    if rc is None:
        return EXIT_CONFIG
    return EXIT_OK if rc == 0 else EXIT_DBT_FAIL


def cmd_selection_record(args: argparse.Namespace) -> int:
    """``offtake selection record`` — persist state:modified[+] as selection.json.

    Exit contract per design D6: 0 when the file was written, 2 on
    configuration errors (no/s3 state dir, missing dbt binary, dbt parse
    failure). The DAG chains it ahead of the build with ``;`` so no outcome
    of this best-effort step can gate the build itself.
    """
    raw = args.state_dir
    if not raw:
        print(
            f"offtake: selection record requires --state-dir (env: {STATE_DIR_ENV})",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    if artifacts.is_s3_uri(str(raw)):
        print(
            "offtake: selection record requires a local state dir "
            "(s3:// state is fetched only by `ci build`)",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    recorded = lineage.record_selection(
        Path(args.project).resolve(),
        Path(raw),
        profiles_dir=Path(args.profiles_dir).resolve() if args.profiles_dir else None,
        target=args.target,
    )
    if not recorded:
        print("offtake: selection not recorded (see warnings above)", file=sys.stderr)
        return EXIT_CONFIG
    return EXIT_OK


# --- machine credentials: `credentials issue|list|revoke|rotate` (D5) -------


def api_headers() -> dict[str, str]:
    """Headers for programmatic ui-api calls: Bearer auth from OFFTAKE_TOKEN (unset → {} = no credential)."""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def _stack_headers(method: str, url: str, body: bytes | None = None) -> dict[str, str]:
    """Headers for one stack call: the bearer credential when configured, else the local
    device signature (add-dev-proxy D2) — signed end-to-end by the CLI, so the proxy only
    ever transports the headers. With neither, ``{}`` keeps today's unauthenticated
    behavior byte-identical.
    """
    headers = api_headers()
    if headers:
        return headers  # bearer wins on the server too; a second identity would be noise
    signed = devstate.sign_stack_request(method, url, body)
    if signed:
        headers.update(signed)
    return headers


def _fmt_ts(value: float | None, missing: str) -> str:
    if value is None:
        return missing
    return datetime.fromtimestamp(value, tz=UTC).isoformat(timespec="seconds")


def _require_credential_store(path: Path) -> bool:
    """list/revoke/rotate need an existing store (exit 2 otherwise); issue creates one."""
    if path.is_file():
        return True
    print(f"offtake: no credential store at {path} (create one with `offtake credentials issue`)", file=sys.stderr)
    return False


def cmd_credentials_issue(args: argparse.Namespace) -> int:
    unknown = [scope for scope in args.scope if scope not in credentials.SCOPE_NAMES]
    if unknown:
        valid = ", ".join(sorted(credentials.SCOPE_NAMES))
        print(f"offtake: unknown scope(s): {', '.join(unknown)} — valid scopes: {valid}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        _meta, token = credentials.CredentialStore(credentials.default_store_path()).issue(
            args.name, args.scope, subject=args.subject
        )
    except OSError as e:
        print(f"offtake: could not write credential store: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(token)  # the token, alone, exactly once: operators capture it with TOKEN=$(...)
    return EXIT_OK


def cmd_credentials_list(args: argparse.Namespace) -> int:
    path = credentials.default_store_path()
    if not _require_credential_store(path):
        return EXIT_CONFIG
    for entry in credentials.CredentialStore(path).list():
        print(
            f"{entry['id']}  {entry['name']}  subject={entry['subject']}  scopes={','.join(entry['scopes'])}  "
            f"created={_fmt_ts(entry['created_at'], '-')}  expires={_fmt_ts(entry['expires_at'], 'never')}  "
            f"revoked={_fmt_ts(entry['revoked_at'], 'no')}"
        )
    return EXIT_OK


def cmd_credentials_revoke(args: argparse.Namespace) -> int:
    path = credentials.default_store_path()
    if not _require_credential_store(path):
        return EXIT_CONFIG
    try:
        meta = credentials.CredentialStore(path).revoke(args.credential_id)
    except credentials.UnknownCredential:
        print(f"offtake: unknown credential id {args.credential_id}", file=sys.stderr)
        return EXIT_CONFIG
    except OSError as e:
        print(f"offtake: could not write credential store: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"revoked {meta['id']} ({meta['name']})")
    return EXIT_OK


def cmd_credentials_rotate(args: argparse.Namespace) -> int:
    path = credentials.default_store_path()
    if not _require_credential_store(path):
        return EXIT_CONFIG
    try:
        _meta, token = credentials.CredentialStore(path).rotate(args.credential_id)
    except credentials.UnknownCredential:
        print(f"offtake: unknown credential id {args.credential_id}", file=sys.stderr)
        return EXIT_CONFIG
    except OSError as e:
        print(f"offtake: could not write credential store: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(token)  # the new token, alone, exactly once
    return EXIT_OK


def _add_api_url_arg(parser: argparse.ArgumentParser) -> None:
    """Shared API-base convention: --api-url > OFFTAKE_API_URL > the resolved
    endpoint > localhost:8080 (filled in :func:`_apply_endpoint_resolution`).

    ``default=None`` is the "not explicitly set" sentinel — resolution in
    ``main()`` supplies the effective base, so an explicit flag still wins
    over every env/endpoint tier.
    """
    parser.add_argument(
        "--api-url",
        default=None,
        help=f"ui-api base URL (env: {API_URL_ENV}; default: --endpoint, then the resolved endpoint, "
        f"then {DEFAULT_API_URL})",
    )


def _add_endpoint_arg(parser: argparse.ArgumentParser) -> None:
    """The documented stack-endpoint precedence (add-dev-proxy D4)."""
    parser.add_argument(
        "--endpoint",
        default=None,
        help=f"stack endpoint (env: {proxy.ENDPOINT_ENV}; default: a running `offtake dev up` proxy, else none)",
    )


def _pr_from_env_schema() -> int | None:
    """PR number from OFFTAKE_CI_SCHEMA=offtake_ci_<n>, else None (the report's pr column)."""
    match = re.fullmatch(r"offtake_ci_(\d+)", os.environ.get(CI_SCHEMA_ENV, "").strip())
    return int(match.group(1)) if match else None


def _add_project_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get(PROJECT_DIR_ENV, ".")),
        help=f"dbt project directory (env: {PROJECT_DIR_ENV}, default: .)",
    )
    parser.add_argument(
        "--target",
        default=os.environ.get(TARGET_ENV),
        help=f"dbt target within the profile (env: {TARGET_ENV})",
    )
    parser.add_argument(
        "--profiles-dir",
        default=os.environ.get(PROFILES_DIR_ENV),
        help=f"directory containing profiles.yml (env: {PROFILES_DIR_ENV}, "
        "default: the project directory)",
    )


def cmd_audit_verify(args: argparse.Namespace) -> int:
    """``offtake audit verify`` — walk the sha256 chain read-only (add-audit-log D7).

    Exit contract: 0 intact, 1 tampered/truncated (problems named on stderr),
    2 store missing or unreadable (configuration error).
    """
    try:
        checked, problems = audit.verify()
    except audit.StoreUnavailable as exc:
        print(f"offtake: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    if problems:
        for problem in problems:
            print(f"offtake: audit: {problem}", file=sys.stderr)
        return EXIT_DBT_FAIL
    print(f"audit trail intact: {checked} event(s) verified")
    return EXIT_OK


def cmd_dev_login(args: argparse.Namespace) -> int:
    """``offtake dev login`` — register this device via browser approval (D1).

    Exit contract: 0 approved, 2 for denial, expiry, an unreachable stack,
    or no resolved endpoint (a configuration problem either way).
    """
    if not args.endpoint:
        print(
            "offtake: no stack endpoint resolved — pass --endpoint, set "
            f"{proxy.ENDPOINT_ENV}, or see docs/dev-proxy.md",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    return devlogin.run_login(args.endpoint, http=_http_json)


def cmd_dev_up(args: argparse.Namespace) -> int:
    """``offtake dev up`` — the AF_UNIX forwarding agent (D3); Ctrl-C exits 0 and removes the socket."""
    return proxy.run_agent(args.upstream)


def cmd_doctor(args: argparse.Namespace) -> int:
    """``offtake doctor`` — local setup against the stack (D8): reports every check, 0/1/2."""
    return doctor.run_doctor(args.endpoint, project=Path(args.project), http=_http_json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="offtake",
        description="Offtake — self-hosted dbt platform: CI contract and orchestrator entrypoint",
    )
    parser.add_argument("--version", action="version", version=f"offtake {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    ci = sub.add_parser("ci", help="CI-agnostic pipeline commands")
    ci_sub = ci.add_subparsers(dest="ci_command", required=True)

    run = ci_sub.add_parser(
        "run",
        help="dbt Cloud CI job replica: lint + deps/parse + state build into offtake_ci_<pr>",
    )
    _add_project_args(run)
    run.add_argument("--pr", type=int, required=True, help="pull request number")
    run.add_argument("--skip-lint", action="store_true", help="skip the dbt lint step")
    run.add_argument(
        "--state-dir",
        default=os.environ.get(STATE_DIR_ENV),
        help=f"prod manifest directory (env: {STATE_DIR_ENV})",
    )
    run.add_argument("--select", default=None, help="override dbt selection (default: state:modified+)")
    run.add_argument("--full-refresh", action="store_true", help="pass --full-refresh to dbt")
    run.add_argument(
        "--execution",
        choices=("local", "delegated", "auto"),
        default="auto",
        help="where dbt executes: local runner, stack runner via the API, or auto probe (default: auto)",
    )
    run.add_argument(
        "--via",
        choices=("store", "api"),
        default="store",
        help="prod-state transport (default: store; api fetches the manifest via GET /api/artifacts/...)",
    )
    _add_api_url_arg(run)
    _add_endpoint_arg(run)
    run.set_defaults(func=cmd_ci_run)

    cleanup = ci_sub.add_parser(
        "cleanup",
        help="drop the ephemeral PR schema (run when a PR is merged/closed)",
    )
    _add_project_args(cleanup)
    cleanup.add_argument("--pr", type=int, required=True, help="pull request number")
    cleanup.set_defaults(func=cmd_ci_cleanup)

    prepare = ci_sub.add_parser("prepare", help="dbt deps + parse; exit 2 on config/parse errors")
    _add_project_args(prepare)
    prepare.set_defaults(func=cmd_ci_prepare)

    build = ci_sub.add_parser(
        "build",
        help="state-based dbt build (state:modified+ --defer when prod artifacts exist)",
    )
    _add_project_args(build)
    build.add_argument(
        "--state-dir",
        default=os.environ.get(STATE_DIR_ENV),
        help=f"directory holding prod manifest.json (env: {STATE_DIR_ENV}, "
        "default: <artifacts-root>/<project>/prod)",
    )
    build.add_argument("--select", default=None, help="override dbt selection (default: state:modified+)")
    build.add_argument("--full-refresh", action="store_true", help="pass --full-refresh to dbt")
    build.add_argument(
        "--pr",
        type=int,
        default=None,
        help=f"pull request number (delegated mode only; default: derived from {CI_SCHEMA_ENV})",
    )
    build.add_argument(
        "--execution",
        choices=("local", "delegated", "auto"),
        default="auto",
        help="where dbt executes: local runner, stack runner via the API, or auto probe (default: auto)",
    )
    build.add_argument(
        "--via",
        choices=("store", "api"),
        default="store",
        help="prod-state transport (default: store; api fetches the manifest via GET /api/artifacts/...)",
    )
    _add_api_url_arg(build)
    _add_endpoint_arg(build)
    build.set_defaults(func=cmd_ci_build)

    ci_report = ci_sub.add_parser(
        "report",
        help="render the CI report from run artifacts (exit 0 whenever produced, 2 on missing/unparseable inputs)",
    )
    ci_report.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get(PROJECT_DIR_ENV, ".")),
        help=f"dbt project directory (env: {PROJECT_DIR_ENV}, default: .)",
    )
    ci_report.add_argument(
        "--pr",
        type=int,
        default=None,
        help="pull request number (default: derived from OFFTAKE_CI_SCHEMA, else null)",
    )
    ci_report.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="output rendering (default: json; markdown is a pure rendering of the same data)",
    )
    ci_report.add_argument(
        "--from",
        dest="from_dir",
        default=None,
        metavar="DIR",
        help="directory holding run_results.json (+ optional selection.json); default target/",
    )
    ci_report.add_argument(
        "--run",
        dest="run_id",
        default=None,
        metavar="ID",
        help="fetch the run's artifacts via GET {api-url}/api/runs/{id}/artifacts/... instead of --from",
    )
    _add_api_url_arg(ci_report)
    _add_endpoint_arg(ci_report)
    ci_report.set_defaults(func=cmd_ci_report)

    ci_worker = ci_sub.add_parser(
        "worker",
        help="runner worker loop: claim queued CI runs off the artifacts mount and execute them",
    )
    ci_worker.add_argument(
        "--once",
        action="store_true",
        help="drain every queued run once, then exit (tests and one-offs)",
    )
    ci_worker.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="seconds between queue polls (default: 2)",
    )
    ci_worker.add_argument(
        "--mount",
        type=Path,
        default=None,
        help="artifacts mount root (env: OFFTAKE_CI_MOUNT; default: the stack mount /workspace/artifacts)",
    )
    ci_worker.add_argument(
        "--workspace-root",
        type=Path,
        default=None,
        help="per-run workspace root (env: OFFTAKE_CI_WORKSPACE_ROOT; default: /tmp/offtake-ci-workspaces)",
    )
    ci_worker.set_defaults(func=cmd_ci_worker)

    art = sub.add_parser("artifacts", help="artifact store commands")
    art_sub = art.add_subparsers(dest="artifacts_command", required=True)
    push = art_sub.add_parser(
        "push",
        help="upload target/manifest.json + run_results.json to the s3 artifact store",
    )
    push.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get(PROJECT_DIR_ENV, ".")),
        help=f"dbt project directory (env: {PROJECT_DIR_ENV}, default: .)",
    )
    push.add_argument(
        "--env",
        default=None,
        help="artifact environment (default: dev-<user> under OFFTAKE_DEV_USER, else prod)",
    )
    push.add_argument(
        "--to",
        default=None,
        help=f"s3:// root (default: {artifacts.ARTIFACTS_ROOT_ENV})",
    )
    push.add_argument(
        "--via",
        choices=("store", "api"),
        default="store",
        help="upload transport (default: store; api POSTs each artifact to /api/artifacts/...)",
    )
    _add_api_url_arg(push)
    _add_endpoint_arg(push)
    push.set_defaults(func=cmd_artifacts_push)

    ensure = art_sub.add_parser(
        "ensure", help="create the artifact bucket if missing (idempotent)",
    )
    ensure.add_argument(
        "--to",
        default=None,
        help=f"s3:// root (default: {artifacts.ARTIFACTS_ROOT_ENV})",
    )
    ensure.set_defaults(func=cmd_artifacts_ensure)
    seed_state = art_sub.add_parser(
        "seed-state",
        help="import an external manifest.json as an environment's state (fresh-stack bootstrap)",
    )
    seed_state.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get(PROJECT_DIR_ENV, ".")),
        help=f"dbt project directory (env: {PROJECT_DIR_ENV}, default: .)",
    )
    seed_state.add_argument(
        "--file",
        type=Path,
        required=True,
        help="path to a dbt manifest.json (local target/ or a dbt Cloud artifact download)",
    )
    seed_state.add_argument("--env", default="prod", help="artifact environment to seed (default: prod)")
    seed_state.add_argument(
        "--force",
        action="store_true",
        help="replace an existing manifest for the environment",
    )
    seed_state.add_argument(
        "--via",
        choices=("store", "api"),
        default="store",
        help="seed transport (default: store; api uses GET-then-POST /api/artifacts/...)",
    )
    _add_api_url_arg(seed_state)
    _add_endpoint_arg(seed_state)
    seed_state.set_defaults(func=cmd_artifacts_seed_state)

    selection = sub.add_parser(
        "selection", help="state-selection commands (lineage blast radius)",
    )
    selection_sub = selection.add_subparsers(dest="selection_command", required=True)
    record = selection_sub.add_parser(
        "record",
        help="record state:modified[+] into target/selection.json (exit 2 on config errors)",
    )
    _add_project_args(record)
    record.add_argument(
        "--state-dir",
        default=os.environ.get(STATE_DIR_ENV),
        help=f"directory holding prod manifest.json (env: {STATE_DIR_ENV})",
    )
    record.set_defaults(func=cmd_selection_record)

    docs = sub.add_parser("docs", help="documentation site")
    docs_sub = docs.add_subparsers(dest="docs_command", required=True)
    docs_build = docs_sub.add_parser("build", help="dbt docs generate for the current branch")
    _add_project_args(docs_build)
    docs_build.set_defaults(func=cmd_docs_build)

    audit_cmd = sub.add_parser("audit", help="audit trail commands")
    audit_sub = audit_cmd.add_subparsers(dest="audit_command", required=True)
    audit_verify = audit_sub.add_parser(
        "verify",
        help="check the append-only trail's hash chain (exit 0 intact, 1 tampered, 2 no store)",
    )
    audit_verify.set_defaults(func=cmd_audit_verify)

    creds = sub.add_parser("credentials", help="machine credential commands")
    creds_sub = creds.add_subparsers(dest="credentials_command", required=True)

    issue = creds_sub.add_parser(
        "issue",
        help="mint a credential (exit 2 on unknown scope); prints the token alone on stdout",
    )
    issue.add_argument("--name", required=True, help="credential name (also the default subject)")
    issue.add_argument(
        "--scope",
        action="append",
        required=True,
        metavar="SCOPE",
        help=f"scope to grant; repeat for more (valid: {', '.join(sorted(credentials.SCOPE_NAMES))})",
    )
    issue.add_argument("--subject", default=None, help="identity the credential acts as (default: --name)")
    issue.set_defaults(func=cmd_credentials_issue)

    listing = creds_sub.add_parser("list", help="credential metadata; never prints a token (exit 2 if no store)")
    listing.set_defaults(func=cmd_credentials_list)

    revoke = creds_sub.add_parser("revoke", help="revoke a credential by id (exit 2 on unknown id / no store)")
    revoke.add_argument("credential_id", metavar="ID", help="credential id, as printed by list")
    revoke.set_defaults(func=cmd_credentials_revoke)

    rotate = creds_sub.add_parser(
        "rotate",
        help="replace a credential's secret; prints the new token alone on stdout",
    )
    rotate.add_argument("credential_id", metavar="ID", help="credential id, as printed by list")
    rotate.set_defaults(func=cmd_credentials_rotate)

    dev = sub.add_parser("dev", help="developer device commands: browser-approved login and the local proxy")
    dev_sub = dev.add_subparsers(dest="dev_command", required=True)

    dev_login = dev_sub.add_parser(
        "login",
        help="register this device through browser approval (exit 0 approved; 2 denied/expired/unreachable)",
    )
    _add_endpoint_arg(dev_login)
    dev_login.set_defaults(func=cmd_dev_login)

    dev_up = dev_sub.add_parser(
        "up",
        help="serve the owner-restricted unix-socket proxy, forwarding signed requests to the stack",
    )
    dev_up.add_argument(
        "--upstream",
        default=os.environ.get(proxy.UPSTREAM_ENV, proxy.DEFAULT_UPSTREAM),
        help=f"stack base URL to forward to (env: {proxy.UPSTREAM_ENV}, default: {proxy.DEFAULT_UPSTREAM})",
    )
    dev_up.set_defaults(func=cmd_dev_up)

    doctor_cmd = sub.add_parser(
        "doctor",
        help="validate local setup against the stack; reports every failing check "
        "(exit 0 all pass, 1 runtime failure, 2 configuration problem)",
    )
    _add_endpoint_arg(doctor_cmd)
    doctor_cmd.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get(PROJECT_DIR_ENV, ".")),
        help=f"dbt project directory (env: {PROJECT_DIR_ENV}, default: .)",
    )
    doctor_cmd.set_defaults(func=cmd_doctor)

    return parser


def _apply_endpoint_resolution(args: argparse.Namespace) -> argparse.Namespace:
    """Resolve the stack endpoint once, before dispatch (add-dev-proxy D4).

    ``resolve_endpoint`` owns the documented precedence — ``--endpoint`` >
    ``OFFTAKE_ENDPOINT`` > a live local proxy > ``None`` — and ``None``
    changes nothing: every subcommand keeps today's local-only behavior and
    exit codes. An explicit ``--api-url`` / ``OFFTAKE_API_URL`` still selects
    the direct API base (CI's documented transport) and outranks the resolved
    endpoint; the endpoint fills the default only when neither is set. A
    ``unix://`` base installs the urllib transport once.
    """
    endpoint = proxy.resolve_endpoint(getattr(args, "endpoint", None))
    args.endpoint = endpoint
    if hasattr(args, "api_url"):
        args.api_url = args.api_url or os.environ.get(API_URL_ENV) or endpoint or DEFAULT_API_URL
    effective = endpoint or getattr(args, "api_url", "") or ""
    if effective.startswith("unix://"):
        proxy.install_transport()
    return args


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _apply_endpoint_resolution(args)
    # Explicit dev identity: derive the personal workspace env before any dbt
    # subprocess, and make prod unreachable for that run (design D1).
    try:
        derived = profiles.apply_dev_identity(getattr(args, "target", None))
        os.environ.update(derived)
        profiles.ensure_workspace_dir(derived)
    except (profiles.ProfileError, OSError) as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
