"""Property-based tests for the pure cores (Hypothesis).

Example-based tests pin known cases; these pin *invariants* over whole input
spaces:

- job-spec parsing never silently coerces types and rejects bad input
  wholesale (not just the shapes we thought of);
- the render layer's task shape follows the job's flags exactly, and the
  build command carries precisely the job's declared dbt arguments;
- profiles.yml rendering round-trips and never invents a target.

Fast profile: the suite must stay seconds-fast (AGENTS.md).
"""

from __future__ import annotations

import shlex
import string

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from offtake.jobspec import Job, JobSpec, JobSpecError, parse_job_spec
from offtake.orchestrators.airflow import DAG_START_DATE, AirflowAdapter, render_dag
from offtake.profiles import build_profile, duckdb_output, render

settings.register_profile(
    "fast",
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("fast")

# Names/cron pieces safe for every consumer: no whitespace/control chars, no
# leading dash (a select like "--full-refresh" would blur flag-vs-value
# assertions in the render properties below).
_NAME = st.text(
    st.characters(blacklist_categories=("Cs", "Cc", "Zs"), blacklist_characters="'\\"),
    min_size=1,
    max_size=20,
)
_SELECT = st.text(string.ascii_letters + "0123456789_.:", min_size=1, max_size=20)
_CRON = st.builds(
    lambda mi, ho, dm, mo, dy: f"{mi} {ho} {dm} {mo} {dy}",
    st.integers(0, 59),
    st.integers(0, 23),
    st.integers(1, 31),
    st.integers(1, 12),
    st.integers(0, 6),
)
_NOT_BOOL = st.integers() | st.text(max_size=8) | st.none() | st.just([])


class TestJobSpecProperties:
    @given(
        name=_NAME,
        schedule=st.none() | _CRON,
        select=st.none() | _SELECT,
        target=st.sampled_from(["dev", "prod", "qa"]),
        full_refresh=st.booleans(),
        freshness=st.booleans(),
        docs_refresh=st.booleans(),
    )
    def test_parse_is_deterministic_and_preserves_fields(
        self,
        name: str,
        schedule: str | None,
        select: str | None,
        target: str,
        full_refresh: bool,
        freshness: bool,
        docs_refresh: bool,
    ) -> None:
        job = {
            "name": name,
            "schedule": schedule,
            "select": select,
            "target": target,
            "full_refresh": full_refresh,
            "freshness": freshness,
            "docs_refresh": docs_refresh,
            # validation invariant (docs/job-spec.md): apply ⇔ target prod
            "apply": target == "prod",
        }
        raw = {"version": 1, "project": "p", "jobs": [job]}
        first, second = parse_job_spec(raw), parse_job_spec(raw)
        assert first == second  # deterministic: same input, same spec
        parsed = first.jobs[0]
        # Fields survive unparsed — no silent coercion or normalization.
        assert (parsed.name, parsed.schedule, parsed.select, parsed.target) == (
            name,
            schedule,
            select,
            target,
        )
        assert parsed.full_refresh is full_refresh
        assert isinstance(parsed.freshness, bool) and isinstance(parsed.docs_refresh, bool)
        assert parsed.apply is job["apply"]

    @given(value=_NOT_BOOL)
    def test_non_boolean_freshness_always_rejected(self, value: object) -> None:
        with pytest.raises(JobSpecError, match="freshness"):
            parse_job_spec({"version": 1, "project": "p", "jobs": [{"name": "j", "freshness": value}]})

    @given(value=_NOT_BOOL)
    def test_non_boolean_docs_refresh_always_rejected(self, value: object) -> None:
        with pytest.raises(JobSpecError, match="docs_refresh"):
            parse_job_spec(
                {"version": 1, "project": "p", "jobs": [{"name": "j", "docs_refresh": value}]}
            )

    @given(
        mi=st.integers(0, 59),
        ho=st.integers(0, 23),
        dm=st.integers(1, 31),
        mo=st.integers(1, 12),
    )
    def test_four_field_schedule_always_rejected(
        self, mi: int, ho: int, dm: int, mo: int
    ) -> None:
        with pytest.raises(JobSpecError, match="5-field cron"):
            parse_job_spec(
                {
                    "version": 1,
                    "project": "p",
                    "jobs": [{"name": "j", "schedule": f"{mi} {ho} {dm} {mo}"}],
                }
            )

    @given(name=_NAME)
    def test_duplicate_names_always_reported(self, name: str) -> None:
        spec = JobSpec(version=1, project="p", jobs=[Job(name=name), Job(name=name)])
        problems = AirflowAdapter().validate(spec)
        assert any("duplicate job name" in p for p in problems)


class TestRenderProperties:
    @given(job=st.builds(Job, name=_NAME, schedule=st.none() | _CRON))
    def test_task_shape_follows_job_flags(self, job: Job) -> None:
        definition = render_dag(job, "/workspace/project")
        expected = ["build"]
        if job.freshness:
            expected += ["freshness", "freshness_report"]
        if job.docs_refresh:
            expected += ["docs_refresh"]
        expected += ["snapshot_run"]  # finalization task, always last
        assert [t.task_id for t in definition.tasks] == expected
        assert definition.schedule == job.schedule
        assert definition.catchup is False
        assert definition.start_date == DAG_START_DATE
        assert all(t.on_failure_callback is not None for t in definition.tasks)
        assert definition.default_args["retries"] >= 1
        if job.docs_refresh:
            ids = [t.task_id for t in definition.tasks]
            idx = ids.index("docs_refresh")
            assert definition.tasks[idx].trigger_rule == "all_success"
            assert definition.tasks[idx].upstream == (ids[idx - 1],)

    @given(
        job=st.builds(
            Job,
            name=_NAME,
            schedule=st.none() | _CRON,
            select=st.none() | _SELECT,
            target=st.sampled_from(["dev", "prod"]),
            full_refresh=st.booleans(),
            defer=st.just(False),  # defer strips --state-dependent args (unit-tested separately)
            freshness=st.booleans(),
            docs_refresh=st.booleans(),
        )
    )
    def test_build_command_carries_exactly_the_jobs_arguments(self, job: Job) -> None:
        definition = render_dag(job, "/workspace/project")
        build_cmd = definition.tasks[0].bash_command
        assert build_cmd is not None
        tokens = shlex.split(build_cmd)
        # Every declared dbt argument appears, in order (subsequence).
        remaining = iter(tokens)
        assert all(any(tok == arg for tok in remaining) for arg in job.dbt_args())
        # Flags present iff the field says so — nothing extra, nothing missing.
        assert ("--select" in tokens) is bool(job.select)
        assert ("--full-refresh" in tokens) is job.full_refresh
        if job.freshness:
            freshness_cmd = next(
                t.bash_command for t in definition.tasks if t.task_id == "freshness"
            )
            assert freshness_cmd is not None
            assert "--target" in shlex.split(freshness_cmd)


class TestProfileProperties:
    @given(
        name=st.text(st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=20),
        keys=st.lists(
            st.text(string.ascii_letters + "0123456789_", min_size=1, max_size=10),
            min_size=1,
            max_size=4,
            unique=True,
        ),
        target=st.text(string.ascii_letters + "0123456789_", min_size=1, max_size=10),
    )
    def test_target_membership_and_yaml_round_trip(
        self, name: str, keys: list[str], target: str
    ) -> None:
        outputs = {k: duckdb_output(f"{k}.duckdb") for k in keys}
        if target in outputs:
            profile = build_profile(name, target, outputs)
            assert yaml.safe_load(render(profile)) == profile
        else:
            with pytest.raises(ValueError, match="not in outputs"):
                build_profile(name, target, outputs)
