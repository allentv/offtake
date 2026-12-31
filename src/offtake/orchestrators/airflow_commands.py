"""dbt/CLI command builders + prod-state fetch/publish tasks (design D2/D3).

Split out of ``offtake.orchestrators.airflow`` (the facade re-exports every
name, so all existing imports keep working).

Command forms: build and freshness run ``dbt`` directly with the job's own
arguments (``Job.dbt_args()``) because ``offtake ci build`` applies CI
semantics of its own — a ``state:modified+`` default and unconditional
state-defer — and exposes no ``--defer`` passthrough, so it cannot express a
job's configured arguments faithfully; changing the CLI contract was off the
table (additive-only, design notes). ``docs_refresh`` runs through the CLI
(``offtake docs build``), which has a subcommand for exactly that. Per design
D2 all of it executes inside the Airflow container, which ships dbt-oss +
the offtake package.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from offtake import artifacts
from offtake.cli import STATE_DIR_ENV, _project_identity
from offtake.jobspec import Job

_LOG = logging.getLogger(__name__)


def _apply_state_dir(project: Path) -> Path:
    """Local dir the apply fetch step materializes the prod manifest into.

    dbt reads ``--state`` from the filesystem only; the dir is per-container
    temp space, and applies are serialized by the pool, so one process owns
    it at a time.
    """
    return Path(tempfile.gettempdir()) / "offtake-prod-state" / _project_identity(project)


def fetch_prod_state(project_dir: str, state_dir: Path) -> None:
    """Materialize the current prod manifest for an apply's ``--state`` (D3).

    Reads the D7 prod key from the artifact store (s3 or filesystem root).
    A missing manifest raises with an actionable message — an apply must
    never silently degrade to a full build.
    """
    root = artifacts.artifacts_root()
    project = _project_identity(Path(project_dir))
    if artifacts.is_s3_uri(root):
        source = artifacts.s3_artifact_prefix(root, project, "prod")
        try:
            found = artifacts.fetch_manifest(source, state_dir)
        except artifacts.ArtifactStoreError as e:
            raise RuntimeError(f"apply state unavailable: {e}") from e
    else:
        manifest = artifacts.artifact_dir(root, project, "prod") / "manifest.json"
        source = str(manifest)
        found = manifest.is_file()
        if found:
            state_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(manifest, state_dir / "manifest.json")
    if not found:
        raise RuntimeError(
            f"no prod manifest at {source} — seed the prod baseline first "
            "(full prod build, then `offtake artifacts push --env prod`), "
            "then re-trigger this apply"
        )


def publish_prod_state(project_dir: str) -> None:
    """Publish ``target/`` artifacts as the new ``<project>/prod`` baseline (D3).

    What makes last-writer-wins true: the next queued apply's state compare
    reads this. Rendered only on the success path (``trigger_rule:
    all_success``), so a failed apply keeps prod's last-good manifest.
    """
    root = artifacts.artifacts_root()
    project = _project_identity(Path(project_dir))
    for location in artifacts.store_run_artifacts(
        Path(project_dir) / "target", root, project, "prod"
    ):
        _LOG.info("published prod state: %s", location)


def _usable_state_dir(project: Path) -> Path | None:
    """Local prod-state dir holding ``manifest.json`` for ``--defer``, or None.

    dbt reads ``--state`` from the filesystem only, so an s3:// artifacts root
    or a not-yet-pushed manifest degrades to a non-deferred build with a
    warning — the same graceful degradation ``offtake ci build`` applies for
    CI (MVP-SCOPE §8.5).
    """
    override = os.environ.get(STATE_DIR_ENV)
    if override:
        candidate = Path(override)
    else:
        candidate = Path(artifacts.artifacts_root()) / _project_identity(project) / "prod"
    return candidate if (candidate / "manifest.json").is_file() else None


def _selection_record_command(project: str, profiles: str, state: Path, target: str) -> str:
    """``offtake selection record`` — persist the state diff for the blast radius.

    Chain separator is ``;`` on purpose: recording is best-effort (design
    D1), so its outcome must never gate the build chained after it — the
    build's own exit code stays the task's exit code either way.
    """
    record = shlex.join(
        [
            "offtake",
            "selection",
            "record",
            "--project",
            project,
            "--profiles-dir",
            profiles,
            "--state-dir",
            str(state),
            "--target",
            target,
        ]
    )
    return f"{record} ; "


def _build_command(job: Job, project: str, profiles: str) -> str:
    """``dbt build`` carrying exactly the job's configured arguments."""
    args = ["dbt", "build", "--write-catalog", "--project-dir", project, "--profiles-dir", profiles]
    args += job.dbt_args()
    record = ""
    if job.defer:
        # job-spec contract: the adapter must also pass --state (docs/job-spec.md).
        state = _usable_state_dir(Path(project))
        if state is None:
            _LOG.warning(
                "job %r: defer requested but no local prod manifest found; "
                "building without --defer",
                job.name,
            )
            args.remove("--defer")
        else:
            pos = args.index("--defer") + 1
            args[pos:pos] = ["--state", str(state)]
            # State-aware build: record the same state dir the build uses.
            record = _selection_record_command(project, profiles, state, job.target)
    return record + shlex.join(args)


def _apply_command(job: Job, project: str, profiles: str) -> str:
    """The apply build: only nodes changed vs the current prod manifest (D3).

    ``select`` is fixed at ``state:modified+`` for apply jobs
    (docs/job-spec.md); ``full_refresh`` passes through as job config.
    The ``--state`` dir is filled by the upstream ``fetch_prod_state`` task.
    """
    state = _apply_state_dir(Path(project))
    args = [
        "dbt",
        "build",
        "--project-dir",
        project,
        "--profiles-dir",
        profiles,
        "--select",
        "state:modified+",
        "--defer",
        "--state",
        str(state),
        "--target",
        "prod",
    ]
    if job.full_refresh:
        args.append("--full-refresh")
    # State-carrying apply: record the selection with the same --state dir
    # the build compares against (the upstream fetch task materializes it).
    return _selection_record_command(project, profiles, state, job.target) + shlex.join(args)


def _fetch_prod_state_callable(project: str) -> Callable[..., None]:
    def _fetch(**_context) -> None:
        fetch_prod_state(project, _apply_state_dir(Path(project)))

    return _fetch


def _publish_prod_state_callable(project: str) -> Callable[..., None]:
    def _publish(**_context) -> None:
        publish_prod_state(project)

    return _publish


def _freshness_command(job: Job, project: str, profiles: str) -> str:
    """``dbt freshness`` over all configured sources, against the job's target.

    No selection passthrough: freshness config lives on the sources, not on
    the job's model selection, and error-level breaches make dbt exit
    non-zero — that failure *is* the freshness task failing (design D5).
    """
    return shlex.join(
        [
            "dbt",
            "freshness",
            "--project-dir",
            project,
            "--profiles-dir",
            profiles,
            "--target",
            job.target,
        ]
    )


def _docs_command(job: Job, project: str) -> str:
    """``offtake docs build`` — the CLI subcommand for docs (D2)."""
    return shlex.join(
        ["offtake", "docs", "build", "--project", project, "--target", job.target]
    )