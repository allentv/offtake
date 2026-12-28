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
from pathlib import Path

from offtake import __version__, artifacts

EXIT_OK = 0
EXIT_DBT_FAIL = 1
EXIT_CONFIG = 2

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
TARGET_ENV = "OFFTAKE_TARGET"
STATE_DIR_ENV = "OFFTAKE_STATE_DIR"
PROFILES_DIR_ENV = "OFFTAKE_PROFILES_DIR"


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


def _state_dir(args: argparse.Namespace) -> Path:
    if args.state_dir:
        return Path(args.state_dir)
    project_name = Path(args.project).resolve().name
    return artifacts.artifact_dir(artifacts.artifacts_root(), project_name, "prod")


def cmd_ci_prepare(args: argparse.Namespace) -> int:
    """deps + parse; any failure is a configuration/parse error (exit 2)."""
    for dbt_args in (["deps"], ["parse"]):
        rc = _run_dbt([*dbt_args, *_common(args)], cwd=args.project)
        if rc != 0:
            return EXIT_CONFIG
    return EXIT_OK


def cmd_ci_build(args: argparse.Namespace) -> int:
    """State-based build against persisted prod artifacts when available."""
    state_dir = _state_dir(args)
    cmd = ["build", *_common(args)]

    select = args.select
    if (state_dir / "manifest.json").exists():
        cmd += ["--defer", "--state", str(state_dir)]
        select = select or "state:modified+"
    elif not select:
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
    return EXIT_OK if rc == 0 else EXIT_DBT_FAIL


def cmd_docs_build(args: argparse.Namespace) -> int:
    """Regenerate the docs site from the current branch."""
    rc = _run_dbt(["docs", "generate", *_common(args)], cwd=args.project)
    if rc is None:
        return EXIT_CONFIG
    return EXIT_OK if rc == 0 else EXIT_DBT_FAIL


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

    docs = sub.add_parser("docs", help="documentation site")
    docs_sub = docs.add_subparsers(dest="docs_command", required=True)
    docs_build = docs_sub.add_parser("build", help="dbt docs generate for the current branch")
    _add_project_args(docs_build)
    docs_build.set_defaults(func=cmd_docs_build)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
