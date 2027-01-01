"""Airflow discovery module (design D1): one DAG per job, no generated files.

Airflow imports this file at every DAG re-parse. It scans the mounted
project directory for ``offtake.jobs.yml`` files, renders each job through
``offtake.orchestrators.airflow`` (pure functions — unit-testable without
Airflow installed), and exposes one DAG object per job as a module global,
which is how Airflow collects DAGs. Spec edits and removals reconcile on the
next re-parse; there is no deploy step and ``dags/`` stays free of
generated files.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from offtake.cli import PROJECT_DIR_ENV
from offtake.jobspec import load_job_spec
from offtake.orchestrators.airflow import DagDefinition, build_dag, render_dag

_LOG = logging.getLogger(__name__)

SPEC_FILENAME = "offtake.jobs.yml"
DEFAULT_PROJECT_DIR = "/workspace/project"  # compose mount for the airflow service


def discover_spec_files(search: Path | str | list[Path | str]) -> list[Path]:
    """Locate job-spec files under `search` — pure apart from stat() calls.

    `search` is a directory (→ its ``offtake.jobs.yml``) or an explicit list
    of directories/files. Missing files are skipped; results keep order and
    are de-duplicated.
    """
    entries = search if isinstance(search, (list, tuple)) else [search]
    found: list[Path] = []
    seen: set[Path] = set()
    for entry in entries:
        path = Path(entry)
        if path.is_dir():
            path = path / SPEC_FILENAME
        if path.is_file() and path not in seen:
            seen.add(path)
            found.append(path)
    return found


def load_dag_definitions(spec_files: list[Path]) -> list[DagDefinition]:
    """Render every job in every spec file into a DAG definition (pure)."""
    return [
        render_dag(job, project_dir=spec_file.parent)
        for spec_file in spec_files
        for job in load_job_spec(spec_file).jobs
    ]


def _materialize() -> None:
    project_dir = os.environ.get(PROJECT_DIR_ENV, DEFAULT_PROJECT_DIR)
    for definition in load_dag_definitions(discover_spec_files(project_dir)):
        globals()[definition.dag_id] = build_dag(definition)


try:
    _materialize()
except ImportError:  # airflow absent (unit tests, lint) — definitions stay importable;
    # a broken job spec raises JobSpecError instead, surfacing in the Airflow UI
    _LOG.debug("airflow is not installed; DAGs not materialized", exc_info=True)
