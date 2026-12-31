"""Job spec loading and validation (MVP-SCOPE §6.1).

The job spec YAML is the contract between Offtake and any orchestrator
adapter. It is versioned; adapters receive a validated ``JobSpec`` and never
parse YAML themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

SPEC_VERSION = 1


class JobSpecError(ValueError):
    """A job spec failed validation. Maps to CLI exit code 2."""


@dataclass(frozen=True)
class Job:
    name: str
    schedule: str | None = None  # standard 5-field cron; None = manual-only
    select: str | None = None  # dbt selection syntax
    target: str = "dev"  # dbt target within the profile
    full_refresh: bool = False
    defer: bool = False  # use prod artifacts for unselected nodes
    freshness: bool = False  # run `dbt freshness` after a successful build
    docs_refresh: bool = False  # regenerate docs site after a successful run
    apply: bool = False  # prod-apply job: the only job allowed to target prod
    approval_exempt: bool = False  # apply jobs only: bypass the approval gate (add-prod-apply-approval D4)

    def dbt_args(self) -> list[str]:
        args: list[str] = []
        if self.select:
            args += ["--select", self.select]
        if self.full_refresh:
            args.append("--full-refresh")
        if self.defer:
            args.append("--defer")
        if self.target:
            args += ["--target", self.target]
        return args


@dataclass(frozen=True)
class JobSpec:
    version: int
    project: str
    jobs: list[Job] = field(default_factory=list)

    def job(self, name: str) -> Job:
        for j in self.jobs:
            if j.name == name:
                return j
        raise JobSpecError(f"unknown job: {name!r}")


def _validate_cron(expr: str, where: str) -> None:
    fields = expr.split()
    if len(fields) != 5:
        raise JobSpecError(
            f"{where}: schedule must be a 5-field cron expression, got {len(fields)} field(s)"
        )


def parse_job_spec(raw: object) -> JobSpec:
    if not isinstance(raw, dict):
        raise JobSpecError("job spec must be a YAML mapping")

    version = raw.get("version")
    if version != SPEC_VERSION:
        raise JobSpecError(f"unsupported job spec version: {version!r} (expected {SPEC_VERSION})")

    project = raw.get("project")
    if not isinstance(project, str) or not project.strip():
        raise JobSpecError("'project' is required and must be a non-empty string")

    jobs_raw = raw.get("jobs")
    if not isinstance(jobs_raw, list) or not jobs_raw:
        raise JobSpecError("'jobs' must be a non-empty list")

    known_keys = {
        "name",
        "schedule",
        "select",
        "target",
        "full_refresh",
        "defer",
        "freshness",
        "docs_refresh",
        "apply",
        "approval_exempt",
    }
    jobs: list[Job] = []
    seen: set[str] = set()
    for i, jr in enumerate(jobs_raw):
        where = f"jobs[{i}]"
        if not isinstance(jr, dict):
            raise JobSpecError(f"{where}: must be a mapping")
        unknown = set(jr) - known_keys
        if unknown:
            raise JobSpecError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
        name = jr.get("name")
        if not isinstance(name, str) or not name.strip():
            raise JobSpecError(f"{where}: 'name' is required and must be a non-empty string")
        where = f"job {name!r}"
        if name in seen:
            raise JobSpecError(f"duplicate job name: {name!r}")
        seen.add(name)
        schedule = jr.get("schedule")
        if schedule is not None:
            if not isinstance(schedule, str):
                raise JobSpecError(f"{where}: 'schedule' must be a string")
            _validate_cron(schedule, where)
        select = jr.get("select")
        if select is not None and not isinstance(select, str):
            raise JobSpecError(f"{where}: 'select' must be a string")
        target = jr.get("target", "dev")
        if not isinstance(target, str) or not target:
            raise JobSpecError(f"{where}: 'target' must be a non-empty string")
        for key in ("freshness", "docs_refresh", "apply", "approval_exempt"):
            value = jr.get(key, False)
            if not isinstance(value, bool):
                raise JobSpecError(f"{where}: {key!r} must be a boolean")
        apply = jr.get("apply", False)
        if target == "prod" and not apply:
            raise JobSpecError(f"{where}: target 'prod' requires 'apply: true' — only apply jobs may write prod")
        if apply and target != "prod":
            raise JobSpecError(f"{where}: 'apply: true' requires target 'prod' — apply jobs write prod")
        approval_exempt = jr.get("approval_exempt", False)
        if approval_exempt and not apply:
            raise JobSpecError(
                f"{where}: 'approval_exempt: true' requires 'apply: true' — only apply jobs are gated"
            )
        jobs.append(
            Job(
                name=name,
                schedule=schedule,
                select=select,
                target=target,
                full_refresh=bool(jr.get("full_refresh", False)),
                defer=bool(jr.get("defer", False)),
                freshness=bool(jr.get("freshness", False)),
                docs_refresh=bool(jr.get("docs_refresh", False)),
                apply=apply,
                approval_exempt=approval_exempt,
            )
        )

    return JobSpec(version=version, project=project, jobs=jobs)


def load_job_spec(path: Path | str) -> JobSpec:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        raise JobSpecError(f"job spec not found: {path}") from None
    except yaml.YAMLError as e:
        raise JobSpecError(f"invalid YAML in {path}: {e}") from None
    return parse_job_spec(raw)
