"""Command groups outside CI and credentials: artifacts store, docs,
selection, audit, and the dev/doctor device commands.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from offtake import artifacts, audit, devlogin, doctor, lineage, proxy

from .cli_core import (
    DOCS_DIR_ENV,
    EXIT_CONFIG,
    EXIT_DBT_FAIL,
    EXIT_OK,
    STATE_DIR_ENV,
    _cli_facade,
    _common,
    _project_identity,
)
from .cli_transport import CiTransportError, _failure_detail, _http_json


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


def _publish_docs(target: Path) -> int:
    """Copy a freshly generated site to ``$OFFTAKE_DOCS_DIR`` (design D1-D4).

    Unset means publish-free behavior identical to before the variable
    existed. The source is listed before the destination is touched, so an
    unreadable ``target/`` leaves the served site alone; the destination is
    cleared before copying (replace, don't merge — no dead links to old
    asset hashes). Any publish fault is a configuration error: exit 2 with
    the offending directory named — never a silent success.
    """
    dest_raw = os.environ.get(DOCS_DIR_ENV)
    if not dest_raw:
        return EXIT_OK
    dest = Path(dest_raw)
    try:
        entries = sorted(target.iterdir())
        dest.mkdir(parents=True, exist_ok=True)
        for stale in dest.iterdir():
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
            else:
                stale.unlink()
        for entry in entries:
            dst = dest / entry.name
            if entry.is_dir() and not entry.is_symlink():
                shutil.copytree(entry, dst)
            else:
                shutil.copy2(entry, dst)
    except OSError as e:
        print(
            f"offtake: cannot publish docs site to {dest} "
            f"({DOCS_DIR_ENV}): {e}",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    print(f"offtake: published docs site to {dest}", file=sys.stderr)
    return EXIT_OK


def cmd_docs_build(args: argparse.Namespace) -> int:
    """Regenerate the docs site from the current branch.

    dbt's docs generate rewrites ``target/run_results.json`` with an empty
    compile result; the run-finalization snapshot (design D4) must still see
    the build's results, so the file is saved around the docs run and
    restored on every exit path. On success the site is published to
    ``$OFFTAKE_DOCS_DIR`` when configured (add-docs-publish D1); a generate
    failure never touches the served directory (D4).
    """
    results = Path(args.project) / "target" / "run_results.json"
    saved = results.read_bytes() if results.is_file() else None
    try:
        rc = _cli_facade()._run_dbt(["docs", "generate", *_common(args)], cwd=args.project)
    finally:
        if saved is not None:
            results.write_bytes(saved)
    if rc is None:
        return EXIT_CONFIG
    if rc != 0:
        return EXIT_DBT_FAIL
    return _publish_docs(Path(args.project) / "target")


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
