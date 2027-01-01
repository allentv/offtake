"""``offtake import dbt-cloud-jobs`` — dbt Cloud jobs export → ``offtake.jobs.yml``.

Thin ``cmd_*`` wrapper mirroring :func:`cli_commands.cmd_artifacts_seed_state`
(design D1): this module validates the exactly-one-source rule, resolves the
output path, delegates mapping to ``dbtcloud_import`` and existing-file
pre-validation to :func:`jobspec.load_job_spec`, and maps every failure to
``EXIT_CONFIG`` (exit 2) with the ``offtake: <msg>`` stderr form. Warnings
from the mapper go to stderr after a successful write and never change the
exit code (design D5).

The write goes through a temp file in the output directory plus
``os.replace`` so an interrupted run can never half-overwrite a reviewed
file (design D6); a failed replace leaves the original bytes intact.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import yaml

from .cli_core import EXIT_CONFIG, EXIT_OK, _project_identity
from .dbtcloud_import import (
    DbtCloudImportError,
    dump_document,
    fetch_jobs,
    format_warning,
    load_jobs_file,
    map_jobs,
)
from .jobspec import JobSpecError, load_job_spec

DEFAULT_CLOUD_URL = "https://cloud.getdbt.com"


def _output_path(args: argparse.Namespace) -> Path:
    """Documented default: ``offtake.jobs.yml`` under ``--project`` unless ``--out``."""
    if args.out is not None:
        return Path(args.out)
    return Path(args.project) / "offtake.jobs.yml"


def _validate_source(args: argparse.Namespace) -> None:
    """Exactly one input source: ``--file`` XOR (``--cloud-token`` AND ``--cloud-project-id``)."""
    has_file = args.file is not None
    has_token = args.cloud_token is not None
    has_project_id = args.cloud_project_id is not None
    if has_file and (has_token or has_project_id):
        raise DbtCloudImportError(
            "--file cannot be combined with --cloud-token/--cloud-project-id — give exactly one source"
        )
    if not has_file and not (has_token or has_project_id):
        raise DbtCloudImportError(
            "no input source: pass --file, or --cloud-token together with --cloud-project-id"
        )
    if not has_file and not (has_token and has_project_id):
        raise DbtCloudImportError("--cloud-token and --cloud-project-id must be given together")


def _load_jobs(args: argparse.Namespace) -> list[dict]:
    if args.file is not None:
        return load_jobs_file(args.file)
    return fetch_jobs(
        args.cloud_token,
        args.cloud_project_id,
        base_url=args.cloud_url or DEFAULT_CLOUD_URL,
    )


def _merge(existing: dict, imported: dict) -> dict:
    """Name-keyed upsert (D6): existing entries replaced in place, new imported
    jobs appended in input order, untouched jobs preserved, and the existing
    file's top-level keys (``version``/``project``) kept as they are."""
    jobs = [dict(job) for job in existing["jobs"]]
    positions = {job["name"]: i for i, job in enumerate(jobs)}
    for job in imported["jobs"]:
        i = positions.get(job["name"])
        if i is None:
            positions[job["name"]] = len(jobs)
            jobs.append(job)
        else:
            jobs[i] = job
    return {**existing, "jobs": jobs}


def _write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via a same-directory temp file + ``os.replace``.

    The replacement is the last step, so any failure before it (or in the
    replace itself) leaves the existing file byte-identical; the temp file is
    removed on the way out.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def cmd_import_dbt_cloud_jobs(args: argparse.Namespace) -> int:
    """Map a dbt Cloud jobs export into a strictly valid ``offtake.jobs.yml``.

    Exit 0 once the file is written (warnings allowed on stderr); exit 2 for
    any configuration, validation, or refusal failure — never 1.
    """
    out = _output_path(args)
    try:
        _validate_source(args)
        existing: dict | None = None
        if out.exists():
            if not args.force:
                print(f"offtake: {out} already exists — pass --force to merge", file=sys.stderr)
                return EXIT_CONFIG
            # D6: an existing file failing jobspec validation exits 2 untouched.
            load_job_spec(out)
            existing = yaml.safe_load(out.read_text())
        jobs = _load_jobs(args)
        project_name = _project_identity(Path(args.project).resolve())
        doc, warnings = map_jobs(jobs, project_name)
        if existing is not None:
            doc = _merge(existing, doc)
        _write_atomic(out, dump_document(doc))
    except DbtCloudImportError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    except JobSpecError as e:
        print(f"offtake: {e}", file=sys.stderr)
        return EXIT_CONFIG
    except (OSError, yaml.YAMLError) as e:
        print(f"offtake: {out}: {e}", file=sys.stderr)
        return EXIT_CONFIG
    for job, attribute, outcome in warnings:
        print(format_warning(job, attribute, outcome), file=sys.stderr)
    return EXIT_OK
