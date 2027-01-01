"""Argument parsing: the shared flag builders and :func:`build_parser`."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from offtake import __version__, artifacts, credentials, proxy

from .cli_ci import (
    cmd_ci_build,
    cmd_ci_cleanup,
    cmd_ci_prepare,
    cmd_ci_report,
    cmd_ci_run,
    cmd_ci_worker,
)
from .cli_commands import (
    cmd_artifacts_ensure,
    cmd_artifacts_push,
    cmd_artifacts_seed_state,
    cmd_audit_verify,
    cmd_dev_login,
    cmd_dev_up,
    cmd_docs_build,
    cmd_doctor,
    cmd_selection_record,
)
from .cli_core import (
    API_URL_ENV,
    CI_SCHEMA_ENV,
    DEFAULT_API_URL,
    PROFILES_DIR_ENV,
    PROJECT_DIR_ENV,
    STATE_DIR_ENV,
    TARGET_ENV,
)
from .cli_credentials import (
    cmd_credentials_issue,
    cmd_credentials_list,
    cmd_credentials_revoke,
    cmd_credentials_rotate,
)
from .cli_develop import cmd_develop_compile, cmd_develop_preview
from .cli_import import DEFAULT_CLOUD_URL, cmd_import_dbt_cloud_jobs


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

    imp = sub.add_parser("import", help="import external job configuration into offtake.jobs.yml")
    imp_sub = imp.add_subparsers(dest="import_command", required=True)
    dbcloud = imp_sub.add_parser(
        "dbt-cloud-jobs",
        help="map a dbt Cloud jobs export into offtake.jobs.yml (exit 0 written, 2 on any config error)",
    )
    dbcloud.add_argument(
        "--project",
        type=Path,
        default=Path(os.environ.get(PROJECT_DIR_ENV, ".")),
        help=f"dbt project directory (env: {PROJECT_DIR_ENV}, default: .)",
    )
    dbcloud.add_argument(
        "--file",
        type=Path,
        default=None,
        help="path to dbt Cloud's exported jobs JSON (primary input source)",
    )
    dbcloud.add_argument(
        "--cloud-token",
        default=None,
        help="dbt Cloud API token (secondary source; requires --cloud-project-id)",
    )
    dbcloud.add_argument(
        "--cloud-project-id",
        default=None,
        help="dbt Cloud project id (secondary source; requires --cloud-token)",
    )
    dbcloud.add_argument(
        "--cloud-url",
        default=None,
        help=f"dbt Cloud API base URL (default: {DEFAULT_CLOUD_URL})",
    )
    dbcloud.add_argument(
        "--out",
        type=Path,
        default=None,
        metavar="PATH",
        help="output file (default: <project>/offtake.jobs.yml)",
    )
    dbcloud.add_argument(
        "--force",
        action="store_true",
        help="merge into an existing output file (name-keyed upsert; jobs absent from the input are kept)",
    )
    dbcloud.set_defaults(func=cmd_import_dbt_cloud_jobs)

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

    develop = sub.add_parser(
        "develop",
        help="server-side develop loop: compile/preview one node through the stack API (no local dbt)",
    )
    develop_sub = develop.add_subparsers(dest="develop_command", required=True)

    develop_compile = develop_sub.add_parser(
        "compile",
        help="compile one node server-side (exit 0 ok, 1 dbt errors, 2 error/no endpoint)",
    )
    develop_compile.add_argument("--select", required=True, help="exact manifest node name to compile")
    _add_endpoint_arg(develop_compile)
    develop_compile.set_defaults(func=cmd_develop_compile)

    develop_preview = develop_sub.add_parser(
        "preview",
        help="preview one node's rows server-side (exit 0 ok, 1 dbt errors, 2 error/no endpoint)",
    )
    develop_preview.add_argument("--select", required=True, help="exact manifest node name to preview")
    develop_preview.add_argument(
        "--limit",
        type=int,
        default=None,
        help="maximum rows to return (server default 100, maximum 1000)",
    )
    _add_endpoint_arg(develop_preview)
    develop_preview.set_defaults(func=cmd_develop_preview)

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
