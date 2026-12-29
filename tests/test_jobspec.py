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
