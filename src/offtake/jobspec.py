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


@dataclass(frozen=True)
class Problem:
    """One validation failure: a message and the path of the field that failed."""

    message: str
    field: str | None = None


class JobSpecError(ValueError):
    """A job spec failed validation. Maps to CLI exit code 2.

    Carries **every** problem found (reconcile-validation-reporting D2):
    ``problems`` is the ordered list in document order, and ``str(exc)``
    joins them one per line — the same multi-line shape deploy-time
    validation has always raised. ``field`` stays the first problem's path
    and ``line``/``column`` the 1-based position of a YAML syntax error, so
    single-problem callers keep exactly the shape they had before.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        field: str | None = None,
        line: int | None = None,
        column: int | None = None,
        problems: list[Problem] | None = None,
    ) -> None:
        if problems is None:
            if message is None:
                raise ValueError("JobSpecError needs a message or a problems list")
            resolved = [Problem(message, field)]
        else:
            resolved = list(problems)
            if not resolved:
                raise ValueError("JobSpecError needs at least one problem")
        super().__init__("\n".join(problem.message for problem in resolved))
        self.problems = resolved
        self.field = resolved[0].field if field is None else field
        self.line = line
        self.column = column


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


def _cron_problem(expr: str, where: str, *, field: str) -> Problem | None:
    """The schedule-shape failure for ``expr``, or None when it is well formed."""
    fields = expr.split()
    if len(fields) != 5:
        return Problem(
            f"{where}: schedule must be a 5-field cron expression, got {len(fields)} field(s)",
            field,
        )
    return None


def parse_job_spec(raw: object) -> JobSpec:
    if not isinstance(raw, dict):
        raise JobSpecError("job spec must be a YAML mapping")

    version = raw.get("version")
    if version != SPEC_VERSION:
        raise JobSpecError(
            f"unsupported job spec version: {version!r} (expected {SPEC_VERSION})", field="version"
        )

    jobs_raw = raw.get("jobs")
    if not isinstance(jobs_raw, list) or not jobs_raw:
        raise JobSpecError("'jobs' must be a non-empty list", field="jobs")

    # From here on nothing raises on the spot: every remaining failure is
    # collected so one pass reports all of them (reconcile-validation-reporting
    # D1/D4). The three structural checks above stay fail-fast — once `jobs`
    # is unusable there is no per-job problem left to evaluate.
    problems: list[Problem] = []

    # `project_name` is narrowed for the return type: an unusable project
    # records a problem (so we raise below) and yields an empty placeholder
    # that never reaches a returned JobSpec.
    project = raw.get("project")
    if isinstance(project, str) and project.strip():
        project_name = project
    else:
        project_name = ""
        problems.append(
            Problem("'project' is required and must be a non-empty string", field="project")
        )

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
            problems.append(Problem(f"{where}: must be a mapping", field=where))
            continue
        unknown = set(jr) - known_keys
        if unknown:
            problems.append(
                Problem(f"{where}: unknown key(s): {', '.join(sorted(unknown))}", field=where)
            )
        name = jr.get("name")
        if not isinstance(name, str) or not name.strip():
            # Placeholder keeps the Job below type-valid; the problem just
            # recorded forces the raise at the end of the pass, so this job
            # never reaches a returned JobSpec.
            name = ""
            problems.append(
                Problem(
                    f"{where}: 'name' is required and must be a non-empty string",
                    field=f"{where}.name",
                )
            )
        else:
            # `seen` is populated even when this job has other problems, so a
            # duplicate is never swallowed by an earlier failure on it (D4).
            if name in seen:
                problems.append(
                    Problem(f"duplicate job name: {name!r}", field=f"jobs[{i}].name")
                )
            seen.add(name)
            where = f"job {name!r}"
        schedule = jr.get("schedule")
        if schedule is not None:
            if not isinstance(schedule, str):
                problems.append(
                    Problem(f"{where}: 'schedule' must be a string", field=f"jobs[{i}].schedule")
                )
            else:
                cron = _cron_problem(schedule, where, field=f"jobs[{i}].schedule")
                if cron is not None:
                    problems.append(cron)
        select = jr.get("select")
        if select is not None and not isinstance(select, str):
            problems.append(Problem(f"{where}: 'select' must be a string", field=f"jobs[{i}].select"))
        target = jr.get("target", "dev")
        target_ok = isinstance(target, str) and bool(target)
        if not target_ok:
            problems.append(
                Problem(f"{where}: 'target' must be a non-empty string", field=f"jobs[{i}].target")
            )
        for key in ("freshness", "docs_refresh", "apply", "approval_exempt"):
            value = jr.get(key, False)
            if not isinstance(value, bool):
                problems.append(
                    Problem(f"{where}: {key!r} must be a boolean", field=f"jobs[{i}].{key}")
                )
        apply = jr.get("apply", False)
        approval_exempt = jr.get("approval_exempt", False)
        # Cross-field rules run only when both inputs are well formed, so a
        # malformed value can never manufacture a second complaint (D4).
        if target_ok and isinstance(apply, bool):
            if target == "prod" and not apply:
                problems.append(
                    Problem(
                        f"{where}: target 'prod' requires 'apply: true' — only apply jobs may write prod",
                        field=f"jobs[{i}].target",
                    )
                )
            if apply and target != "prod":
                problems.append(
                    Problem(
                        f"{where}: 'apply: true' requires target 'prod' — apply jobs write prod",
                        field=f"jobs[{i}].apply",
                    )
                )
        if (
            isinstance(approval_exempt, bool)
            and isinstance(apply, bool)
            and approval_exempt
            and not apply
        ):
            problems.append(
                Problem(
                    f"{where}: 'approval_exempt: true' requires 'apply: true' — only apply jobs are gated",
                    field=f"jobs[{i}].approval_exempt",
                )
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

    if problems:
        raise JobSpecError(problems=problems)

    return JobSpec(version=version, project=project_name, jobs=jobs)


def _yaml_error(message: str, error: yaml.YAMLError) -> JobSpecError:
    """Wrap a YAML syntax failure with the parser's 1-based line/column (D2).

    ``problem_mark`` is where parsing actually failed; ``context_mark``
    covers errors that only carry the enclosing construct.
    """
    mark = getattr(error, "problem_mark", None) or getattr(error, "context_mark", None)
    return JobSpecError(
        message,
        line=mark.line + 1 if mark is not None else None,
        column=mark.column + 1 if mark is not None else None,
    )


def parse_job_spec_text(text: str) -> JobSpec:
    """Parse a job spec from YAML text — the validate endpoint's entry point.

    Syntax failures become ``JobSpecError`` with 1-based ``line``/``column``
    attached (messages unchanged in wording); semantic validation then
    delegates to :func:`parse_job_spec`, which reports every violation it
    finds in document order. Callers are responsible for passing a string
    (the endpoint rejects non-string input as ``invalid_request`` first).
    """
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise _yaml_error(f"invalid YAML: {e}", e) from None
    return parse_job_spec(raw)


def load_job_spec(path: Path | str) -> JobSpec:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        raise JobSpecError(f"job spec not found: {path}") from None
    except yaml.YAMLError as e:
        raise _yaml_error(f"invalid YAML in {path}: {e}", e) from None
    return parse_job_spec(raw)


#: Scaffold presets served by ``GET /api/jobs/templates`` (add-job-scaffold
#: D3): literal YAML beside the schema it must satisfy — every value parses
#: through :func:`parse_job_spec` as-is, with ``project: your_project`` as
#: the non-empty placeholder and field order matching ``docs/job-spec.md``.
JOB_TEMPLATES: dict[str, str] = {
    "nightly": (
        "version: 1\n"
        "project: your_project\n"
        "jobs:\n"
        "  - name: nightly\n"
        '    schedule: "0 3 * * *"\n'
        "    select: tag:daily\n"
        "    target: dev\n"
        "    apply: false\n"
    ),
    "manual": (
        "version: 1\n"
        "project: your_project\n"
        "jobs:\n"
        "  - name: my_manual_job\n"
        "    target: dev\n"
    ),
    "apply": (
        "version: 1\n"
        "project: your_project\n"
        "jobs:\n"
        "  - name: apply_prod\n"
        "    target: prod\n"
        "    apply: true\n"
    ),
}
