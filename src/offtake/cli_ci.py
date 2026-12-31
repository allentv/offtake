"""The ``offtake ci`` command group: dbt Cloud CI-job replica runs, the
delegated stack runner (pack / create / poll), cleanup, report, and worker.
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
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

from offtake import artifacts, lineage, report

from .cli_core import (
    CI_POLL_MAX_CONSECUTIVE_FAILURES,
    CI_RUN_STATUSES,
    CI_SCHEMA_ENV,
    CI_TERMINAL_EXIT,
    EXIT_CONFIG,
    EXIT_DBT_FAIL,
    EXIT_OK,
    SOURCE_EXCLUDED_DIRS,
    SOURCE_EXCLUDED_SUFFIXES,
    _cli_facade,
    _common,
    _project_identity,
    _state_dir,
    ci_schema_name,
)
from .cli_transport import (
    CiTransportError,
    _failure_detail,
    _http_json,
    probe_topology,
)


def _prepare(args: argparse.Namespace) -> int:
    """deps + parse; any failure is a configuration/parse error (exit 2)."""
    for dbt_args in (["deps"], ["parse"]):
        rc = _cli_facade()._run_dbt([*dbt_args, *_common(args)], cwd=args.project)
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

    rc = _cli_facade()._run_dbt(cmd, cwd=args.project)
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
        rc = _cli_facade()._run_dbt(["lint", *_common(args)], cwd=args.project)
        if rc is None:
            return EXIT_CONFIG
        if rc != 0:
            return EXIT_DBT_FAIL

    rc = _prepare(args)
    if rc != EXIT_OK:
        return rc
    return _ci_build_local(args)


# --- execution modes: `--execution local|delegated|auto` (spec, design D5/D3) ---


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
                    time.sleep(_cli_facade().CI_POLL_INTERVAL_S)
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
        time.sleep(_cli_facade().CI_POLL_INTERVAL_S)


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
    rc = _cli_facade()._run_dbt(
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


def _pr_from_env_schema() -> int | None:
    """PR number from OFFTAKE_CI_SCHEMA=offtake_ci_<n>, else None (the report's pr column)."""
    match = re.fullmatch(r"offtake_ci_(\d+)", os.environ.get(CI_SCHEMA_ENV, "").strip())
    return int(match.group(1)) if match else None
