import pytest
import yaml

from offtake.jobspec import (
    JOB_TEMPLATES,
    JobSpecError,
    load_job_spec,
    parse_job_spec,
    parse_job_spec_text,
)

VALID = {
    "version": 1,
    "project": "offtake_sample",
    "jobs": [
        {"name": "nightly", "schedule": "0 3 * * *", "select": "tag:daily", "target": "dev"},
        {"name": "on-demand", "full_refresh": True},
    ],
}


def test_parse_valid_spec():
    spec = parse_job_spec(VALID)
    assert spec.version == 1
    assert len(spec.jobs) == 2
    assert spec.jobs[0].schedule == "0 3 * * *"
    assert spec.jobs[1].full_refresh is True


def test_job_lookup_and_unknown():
    spec = parse_job_spec(VALID)
    assert spec.job("nightly").target == "dev"
    with pytest.raises(JobSpecError, match="unknown job"):
        spec.job("nope")


def test_dbt_args_selection():
    spec = parse_job_spec(VALID)
    args = spec.job("nightly").dbt_args()
    assert args == ["--select", "tag:daily", "--target", "dev"]
    assert "--full-refresh" in spec.job("on-demand").dbt_args()


def test_freshness_and_docs_refresh_parse_when_present():
    spec = parse_job_spec(
        {**VALID, "jobs": [{"name": "a", "freshness": True, "docs_refresh": True}]}
    )
    job = spec.job("a")
    assert job.freshness is True
    assert job.docs_refresh is True


def test_freshness_and_docs_refresh_default_false():
    spec = parse_job_spec(VALID)
    for job in spec.jobs:
        assert job.freshness is False
        assert job.docs_refresh is False


# --- apply jobs (prod write path) ------------------------------------------


def test_apply_defaults_false():
    spec = parse_job_spec(VALID)
    for job in spec.jobs:
        assert job.apply is False


def test_apply_job_parses_with_prod_target():
    spec = parse_job_spec(
        {**VALID, "jobs": [{"name": "ship", "target": "prod", "apply": True, "select": "tag:daily"}]}
    )
    job = spec.job("ship")
    assert job.apply is True
    assert job.target == "prod"


@pytest.mark.parametrize("value", ["yes", 1, "true"])
def test_apply_rejects_non_boolean(value):
    with pytest.raises(JobSpecError, match="must be a boolean"):
        parse_job_spec({**VALID, "jobs": [{"name": "a", "target": "prod", "apply": value}]})


def test_prod_target_without_apply_is_rejected_naming_the_job():
    with pytest.raises(JobSpecError, match="job 'ship'.*apply: true"):
        parse_job_spec({**VALID, "jobs": [{"name": "ship", "target": "prod"}]})


def test_apply_with_non_prod_target_is_rejected_naming_the_job():
    with pytest.raises(JobSpecError, match="job 'nightly'.*target 'prod'"):
        parse_job_spec({**VALID, "jobs": [{"name": "nightly", "target": "dev", "apply": True}]})


def test_apply_validates_cleanly_end_to_end():
    spec = parse_job_spec(
        {**VALID, "jobs": [{"name": "ship", "target": "prod", "apply": True}]}
    )
    assert spec.job("ship").apply is True


@pytest.mark.parametrize(
    ("key", "value"),
    [("freshness", "yes"), ("freshness", 1), ("docs_refresh", "yes"), ("docs_refresh", 1)],
)
def test_freshness_and_docs_refresh_reject_non_boolean(key, value):
    with pytest.raises(JobSpecError, match="must be a boolean"):
        parse_job_spec({**VALID, "jobs": [{"name": "a", key: value}]})


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ({**VALID, "version": 2}, "unsupported job spec version"),
        ({**VALID, "project": ""}, "'project' is required"),
        ({**VALID, "jobs": []}, "non-empty list"),
        ({**VALID, "jobs": [{"name": "a"}, {"name": "a"}]}, "duplicate job name"),
        ({**VALID, "jobs": [{"name": "a", "schedule": "0 3 * *"}]}, "5-field cron"),
        ({**VALID, "jobs": [{"name": "a", "bogus": 1}]}, "unknown key"),
        ({**VALID, "jobs": [{"schedule": "0 3 * * *"}]}, "'name' is required"),
        ("not a mapping", "must be a YAML mapping"),
    ],
)
def test_validation_errors(raw, match):
    with pytest.raises(JobSpecError, match=match):
        parse_job_spec(raw)


def test_load_from_file(tmp_path):
    import yaml

    p = tmp_path / "jobs.yml"
    p.write_text(yaml.safe_dump(VALID))
    assert load_job_spec(p).project == VALID["project"]


def test_load_missing_file(tmp_path):
    with pytest.raises(JobSpecError, match="not found"):
        load_job_spec(tmp_path / "absent.yml")


# --- approval_exempt (add-prod-apply-approval task 1.1, design D4) ----------


def test_approval_exempt_defaults_off_and_validates_unchanged():
    spec = parse_job_spec(VALID)
    for job in spec.jobs:
        assert job.approval_exempt is False


def test_approval_exempt_true_on_apply_job_validates():
    spec = parse_job_spec(
        {
            **VALID,
            "jobs": [
                {"name": "ship", "target": "prod", "apply": True, "approval_exempt": True}
            ],
        }
    )
    assert spec.job("ship").approval_exempt is True


@pytest.mark.parametrize("value", ["yes", 1, "true"])
def test_approval_exempt_rejects_non_boolean_naming_the_job(value):
    with pytest.raises(JobSpecError, match="job 'ship'.*approval_exempt.*must be a boolean"):
        parse_job_spec(
            {**VALID, "jobs": [{"name": "ship", "target": "prod", "apply": True, "approval_exempt": value}]}
        )


def test_approval_exempt_on_non_apply_job_is_rejected_naming_the_job():
    with pytest.raises(JobSpecError, match="job 'nightly'.*approval_exempt.*requires 'apply: true'"):
        parse_job_spec({**VALID, "jobs": [{"name": "nightly", "target": "dev", "approval_exempt": True}]})


# --- structured error context (add-job-scaffold tasks 1.1/1.2) -------------


@pytest.mark.parametrize(
    ("raw", "field", "message"),
    [
        # Document root: no field path exists, and the message is unchanged.
        ("not a mapping", None, "job spec must be a YAML mapping"),
        ({**VALID, "version": 2}, "version", "unsupported job spec version: 2 (expected 1)"),
        ({**VALID, "project": ""}, "project", "'project' is required and must be a non-empty string"),
        ({**VALID, "jobs": []}, "jobs", "'jobs' must be a non-empty list"),
        ({**VALID, "jobs": ["nope"]}, "jobs[0]", "jobs[0]: must be a mapping"),
        ({**VALID, "jobs": [{"name": "a", "bogus": 1}]}, "jobs[0]", "jobs[0]: unknown key(s): bogus"),
        (
            {**VALID, "jobs": [{"schedule": "0 3 * * *"}]},
            "jobs[0].name",
            "jobs[0]: 'name' is required and must be a non-empty string",
        ),
        ({**VALID, "jobs": [{"name": "a"}, {"name": "a"}]}, "jobs[1].name", "duplicate job name: 'a'"),
        (
            {**VALID, "jobs": [{"name": "a", "schedule": 1}]},
            "jobs[0].schedule",
            "job 'a': 'schedule' must be a string",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "schedule": "0 3 * *"}]},
            "jobs[0].schedule",
            "job 'a': schedule must be a 5-field cron expression, got 4 field(s)",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "select": 1}]},
            "jobs[0].select",
            "job 'a': 'select' must be a string",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "target": ""}]},
            "jobs[0].target",
            "job 'a': 'target' must be a non-empty string",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "freshness": "yes"}]},
            "jobs[0].freshness",
            "job 'a': 'freshness' must be a boolean",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "target": "prod"}]},
            "jobs[0].target",
            "job 'a': target 'prod' requires 'apply: true' — only apply jobs may write prod",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "apply": "yes"}]},
            "jobs[0].apply",
            "job 'a': 'apply' must be a boolean",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "target": "dev", "apply": True}]},
            "jobs[0].apply",
            "job 'a': 'apply: true' requires target 'prod' — apply jobs write prod",
        ),
        (
            {**VALID, "jobs": [{"name": "a", "approval_exempt": True}]},
            "jobs[0].approval_exempt",
            "job 'a': 'approval_exempt: true' requires 'apply: true' — only apply jobs are gated",
        ),
    ],
)
def test_every_raise_site_carries_field_path_and_unchanged_message(raw, field, message):
    """Task 1.1: structured context is additive — the message bytes stay put."""
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec(raw)
    assert excinfo.value.field == field
    assert str(excinfo.value) == message
    assert excinfo.value.line is None
    assert excinfo.value.column is None


def test_parse_text_parses_valid_yaml():
    spec = parse_job_spec_text(yaml.safe_dump(VALID))
    assert spec.project == VALID["project"]
    assert [job.name for job in spec.jobs] == ["nightly", "on-demand"]


def test_parse_text_reports_1_based_line_and_column_for_broken_yaml():
    text = "version: 1\nproject: x\njobs:\n  - name: 'nightly\n"
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec_text(text)
    error = excinfo.value
    assert error.line == 5  # 1-based, from the YAML parser's problem mark
    assert error.column == 1
    assert error.field is None
    assert str(error).startswith("invalid YAML:")


def test_structural_error_stops_validation_and_reports_alone():
    # version is wrong AND project is empty AND jobs is empty: the structural
    # failure is all that can be evaluated, so it reports alone.
    text = "version: 2\nproject: ''\njobs: []\n"
    with pytest.raises(JobSpecError) as from_text:
        parse_job_spec_text(text)
    with pytest.raises(JobSpecError) as from_object:
        parse_job_spec(yaml.safe_load(text))
    assert str(from_text.value) == str(from_object.value) == "unsupported job spec version: 2 (expected 1)"
    assert from_text.value.field == "version"
    assert from_text.value.line is None  # semantic errors carry no position
    assert len(from_text.value.problems) == 1


def test_every_violation_is_reported_in_document_order():
    # Five distinct violations across three jobs — all reported, in the
    # order the author wrote them (reconcile-validation-reporting).
    raw = {
        "version": 1,
        "project": "p",
        "jobs": [
            {"name": "a", "target": "prod", "bogus": 1},
            {"name": "a", "schedule": "* * *"},
            {"target": "dev"},
        ],
    }
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec(raw)
    error = excinfo.value
    assert [(p.field, p.message) for p in error.problems] == [
        ("jobs[0]", "jobs[0]: unknown key(s): bogus"),
        (
            "jobs[0].target",
            "job 'a': target 'prod' requires 'apply: true' — only apply jobs may write prod",
        ),
        ("jobs[1].name", "duplicate job name: 'a'"),
        ("jobs[1].schedule", "job 'a': schedule must be a 5-field cron expression, got 3 field(s)"),
        ("jobs[2].name", "jobs[2]: 'name' is required and must be a non-empty string"),
    ]
    # The first problem still owns field/message, and str() is one line each.
    assert error.field == "jobs[0]"
    assert str(error).splitlines() == [p.message for p in error.problems]


def test_invalid_project_does_not_mask_other_violations():
    # An unusable project must collect, not short-circuit: the job's own
    # violation has to surface alongside it.
    raw = {"version": 1, "project": "", "jobs": [{"name": "a", "target": "prod"}]}
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec(raw)
    assert [p.field for p in excinfo.value.problems] == ["project", "jobs[0].target"]


def test_duplicate_is_still_reported_when_an_earlier_job_also_fails():
    # `seen` must be populated even for jobs that produced other problems,
    # or a duplicate would be swallowed (design D4).
    raw = {
        "version": 1,
        "project": "p",
        "jobs": [
            {"name": "a", "bogus": 1},
            {"name": "a"},
        ],
    }
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec(raw)
    fields = [p.field for p in excinfo.value.problems]
    assert fields == ["jobs[0]", "jobs[1].name"]


def test_malformed_inputs_never_manufacture_a_cross_field_complaint():
    # A non-string target and a non-boolean apply each report on their own
    # terms; neither feeds the prod/apply rule (design D4).
    raw = {"version": 1, "project": "p", "jobs": [{"name": "a", "target": 123, "apply": True}]}
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec(raw)
    assert [(p.field, p.message) for p in excinfo.value.problems] == [
        ("jobs[0].target", "job 'a': 'target' must be a non-empty string"),
    ]


def test_single_problem_keeps_the_exact_pre_reconciliation_shape():
    raw = {**VALID, "project": ""}
    with pytest.raises(JobSpecError) as excinfo:
        parse_job_spec(raw)
    error = excinfo.value
    assert len(error.problems) == 1
    assert str(error) == "'project' is required and must be a non-empty string"
    assert error.field == "project"
    assert error.line is None
    assert error.column is None


# --- job templates (task 2.1) -----------------------------------------------

DOC_FIELD_ORDER = [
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
]


def test_job_template_presets_are_exactly_the_three():
    assert set(JOB_TEMPLATES) == {"nightly", "manual", "apply"}


@pytest.mark.parametrize("preset", ["nightly", "manual", "apply"])
def test_every_template_parses_as_is_with_docs_field_order(preset):
    text = JOB_TEMPLATES[preset]
    spec = parse_job_spec_text(text)  # as returned, no edits
    assert spec.version == 1
    assert spec.project == "your_project"  # non-empty placeholder
    assert spec.jobs
    assert "project: your_project" in text
    job_keys = list(yaml.safe_load(text)["jobs"][0])
    assert job_keys == [key for key in DOC_FIELD_ORDER if key in job_keys]


def test_nightly_template_is_a_scheduled_non_prod_job():
    spec = parse_job_spec_text(JOB_TEMPLATES["nightly"])
    job = spec.jobs[0]
    assert job.schedule is not None
    assert len(job.schedule.split()) == 5  # standard 5-field cron
    assert job.apply is False
    assert job.target != "prod"
    assert "prod" not in JOB_TEMPLATES["nightly"]


def test_manual_template_is_manual_only():
    spec = parse_job_spec_text(JOB_TEMPLATES["manual"])
    assert all(job.schedule is None for job in spec.jobs)
    assert "schedule" not in JOB_TEMPLATES["manual"]


def test_apply_template_targets_prod_with_apply():
    spec = parse_job_spec_text(JOB_TEMPLATES["apply"])
    job = spec.jobs[0]
    assert job.target == "prod"
    assert job.apply is True
