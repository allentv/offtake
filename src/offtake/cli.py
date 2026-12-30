"""Offtake CLI — the CI and orchestrator entrypoint (MVP-SCOPE §6.2).

Exit-code contract (documented in docs/job-spec.md and README):
    0  pass
    1  dbt test/build failure
    2  configuration or parse error (including missing dbt binary)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import yaml

from offtake import __version__, artifacts, credentials, lineage, profiles

EXIT_OK = 0
EXIT_DBT_FAIL = 1
EXIT_CONFIG = 2

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
TARGET_ENV = "OFFTAKE_TARGET"
STATE_DIR_ENV = "OFFTAKE_STATE_DIR"
PROFILES_DIR_ENV = "OFFTAKE_PROFILES_DIR"
CI_SCHEMA_ENV = "OFFTAKE_CI_SCHEMA"
TOKEN_ENV = "OFFTAKE_TOKEN"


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
    """Prod-state location: a local dir, or an s3:// prefix (kept as str)."""
    if args.state_dir:
        raw = str(args.state_dir)
        return raw if artifacts.is_s3_uri(raw) else Path(raw)
    root = artifacts.artifacts_root()
    project = _project_identity(Path(args.project).resolve())
    if artifacts.is_s3_uri(root):
        return artifacts.s3_artifact_prefix(root, project, "prod")
    return artifacts.artifact_dir(root, project, "prod")


def _prepare(args: argparse.Namespace) -> int:
    """deps + parse; any failure is a configuration/parse error (exit 2)."""
    for dbt_args in (["deps"], ["parse"]):
        rc = _run_dbt([*dbt_args, *_common(args)], cwd=args.project)
        if rc != 0:
            return EXIT_CONFIG
    return EXIT_OK


def cmd_ci_prepare(args: argparse.Namespace) -> int:
    return _prepare(args)


def cmd_ci_build(args: argparse.Namespace) -> int:
    """State-based build against persisted prod artifacts when available.

    ``state_dir`` may be an s3:// prefix — the manifest is fetched into a
    temp dir first; a missing object degrades to a full build (warning),
    while store connectivity problems are hard errors (exit 2).
    """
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


def cmd_ci_run(args: argparse.Namespace) -> int:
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
    return cmd_ci_build(args)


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


def cmd_artifacts_push(args: argparse.Namespace) -> int:
    """Upload target/ artifacts to the s3 store (prod runs publish state).

    ``--env`` defaults to ``dev-<user>`` under ``OFFTAKE_DEV_USER`` and to
    ``prod`` otherwise — CI/prod keys are unchanged without an identity.
    """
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


def cmd_artifacts_seed_state(args: argparse.Namespace) -> int:
    """Bootstrap an environment's state from an external manifest.json.

    Validation, project-name matching, and overwrite refusal live in
    ``artifacts.seed_manifest``; every failure is a configuration error
    (exit 2). Seeding never runs dbt — it only makes state comparison
    available to the existing consumers.
    """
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
    build.set_defaults(func=cmd_ci_build)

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

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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
