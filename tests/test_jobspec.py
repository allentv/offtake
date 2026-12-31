import pytest

from offtake.jobspec import JobSpecError, load_job_spec, parse_job_spec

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
