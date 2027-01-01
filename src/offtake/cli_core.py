"""Shared constants and low-level helpers behind the ``offtake`` CLI modules.

``offtake.cli`` re-exports this whole surface, so ``from offtake.cli import X``
and ``cli.X`` keep resolving for existing callers.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

from offtake import artifacts

EXIT_OK = 0
EXIT_DBT_FAIL = 1
EXIT_CONFIG = 2

PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
TARGET_ENV = "OFFTAKE_TARGET"
STATE_DIR_ENV = "OFFTAKE_STATE_DIR"
PROFILES_DIR_ENV = "OFFTAKE_PROFILES_DIR"
DOCS_DIR_ENV = "OFFTAKE_DOCS_DIR"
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


def _cli_facade():
    """The ``offtake.cli`` facade module, resolved at call time.

    ``worker._invoke`` and the test-suite patch ``_run_dbt`` and
    ``CI_POLL_INTERVAL_S`` onto that module, so command code reads those
    names back through it instead of binding copies here. The import stays
    inside the function: ``offtake.cli`` imports this module while it is
    still initialising, so a top-level import would cycle.
    """
    from offtake import cli

    return cli
