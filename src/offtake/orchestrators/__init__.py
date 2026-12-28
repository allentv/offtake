"""Orchestrator adapter interface (MVP-SCOPE §6.1).

Jobs are declared once as a ``JobSpec``; an adapter renders them into the
orchestrator's primitives. MVP ships the Airflow adapter (built in M1);
a Dagster adapter maps the same JobSpec unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from offtake.jobspec import JobSpec


@runtime_checkable
class OrchestratorAdapter(Protocol):
    def validate(self, spec: JobSpec) -> list[str]:
        """Return a list of problems; empty means the spec is deployable."""
        ...

    def deploy(self, project: Path, spec: JobSpec) -> None:
        """Render the spec into the orchestrator (e.g. write DAG files)."""
        ...

    def trigger(self, job_name: str, overrides: dict | None = None) -> str:
        """Start a run; return a run id usable with ``status``."""
        ...

    def status(self, run_id: str) -> str:
        """Return one of: queued | running | success | failed."""
        ...
