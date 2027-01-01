"""Offtake CLI — the CI and orchestrator entrypoint (MVP-SCOPE §6.2).

Exit-code contract (documented in docs/job-spec.md and README):
    0  pass
    1  dbt test/build failure
    2  configuration or parse error (including missing dbt binary)

This module is the argparse facade: the command groups, stack transport, and
shared helpers live in the ``offtake.cli_*`` submodules and are re-exported
here, so every historical ``from offtake.cli import X`` / ``cli.X`` reference
resolves unchanged.
"""

# ruff: noqa: F401

from __future__ import annotations

import argparse
import os
import sys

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

from .cli_ci import (
    _ci_build_local,
    _ci_delegated,
    _ci_run_local,
    _dispatch_execution,
    _fetch_state_via_api,
    _pack_source,
    _persist_dev_artifacts,
    _poll_delegated,
    _pr_from_env_schema,
    _prepare,
    _write_ci_run_record,
    cmd_ci_build,
    cmd_ci_cleanup,
    cmd_ci_prepare,
    cmd_ci_report,
    cmd_ci_run,
    cmd_ci_worker,
)
from .cli_commands import (
    _push_via_api,
    _seed_via_api,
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
    API_TIMEOUT_S,
    API_URL_ENV,
    CI_POLL_INTERVAL_S,
    CI_POLL_MAX_CONSECUTIVE_FAILURES,
    CI_RUN_STATUSES,
    CI_SCHEMA_ENV,
    CI_TERMINAL_EXIT,
    DEFAULT_API_URL,
    DOCS_DIR_ENV,
    EXIT_CONFIG,
    EXIT_DBT_FAIL,
    EXIT_OK,
    PROFILES_DIR_ENV,
    PROJECT_DIR_ENV,
    SOURCE_EXCLUDED_DIRS,
    SOURCE_EXCLUDED_SUFFIXES,
    STATE_DIR_ENV,
    TARGET_ENV,
    TOKEN_ENV,
    TOPOLOGY_PROBE_TIMEOUT_S,
    _cli_facade,
    _common,
    _project_identity,
    _run_dbt,
    _state_dir,
    ci_schema_name,
)
from .cli_credentials import (
    _fmt_ts,
    _require_credential_store,
    cmd_credentials_issue,
    cmd_credentials_list,
    cmd_credentials_revoke,
    cmd_credentials_rotate,
)
from .cli_develop import _post_raw, cmd_develop_compile, cmd_develop_preview
from .cli_import import DEFAULT_CLOUD_URL, cmd_import_dbt_cloud_jobs
from .cli_parser import _add_api_url_arg, _add_endpoint_arg, _add_project_args, build_parser
from .cli_transport import (
    CiTransportError,
    _failure_detail,
    _http_json,
    _is_timeout,
    _stack_headers,
    _transport_detail,
    api_headers,
    probe_topology,
)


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