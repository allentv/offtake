"""Mapping-core tests for the dbt Cloud importer (add-dbcloud-import 1.1-1.3)."""

import pytest

from offtake.dbtcloud_import import DbtCloudImportError, map_jobs
from offtake.jobspec import parse_job_spec


def map_one(job: dict, project: str = "sample_project") -> tuple[dict, list[tuple[str, str, str]]]:
    doc, warnings = map_jobs([job], project)
    assert len(doc["jobs"]) == 1
    return doc["jobs"][0], warnings


def assert_valid(document: dict) -> None:
    parse_job_spec(document)  # raises JobSpecError on any schema violation


def sched_job(**schedule_fields: object) -> dict:
    return {
        "name": "nightly",
        "triggers": {"schedule": True},
        "schedule": schedule_fields,
        "settings": {"target_name": "dev"},
        "execute_steps": ["dbt build --select tag:daily"],
    }


MANUAL = {"triggers": {"schedule": False}}  # explicit scheduling-off: silent manual-only


# --- 1.1 registry: mapped / ignored / catch-all ----------------------------


def test_mapped_attribute_becomes_output_key():
    out, warnings = map_one(
        {
            "name": "n",
            **MANUAL,
            "execute_steps": ["dbt build --select tag:daily --full-refresh"],
        }
    )
    assert out == {"name": "n", "select": "tag:daily", "full_refresh": True}
    assert warnings == []


def test_ignored_metadata_is_silent_and_never_emitted():
    out, warnings = map_one(
        {
            "name": "n",
            **MANUAL,
            "id": 42,
            "account_id": 7,
            "project_id": 3,
            "job_type": "scheduled",
            "dbt_version": "1.5.0",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z",
        }
    )
    assert warnings == []
    assert out == {"name": "n"}


def test_unknown_attribute_warns_and_is_never_emitted():
    out, warnings = map_one({"name": "n", **MANUAL, "future_widget": {"a": 1}})
    assert "future_widget" not in out
    assert warnings == [("n", "future_widget", "unsupported: not imported (unrecognized attribute)")]


def test_deleted_job_is_skipped_with_warning():
    doc, warnings = map_jobs(
        [{"name": "gone", "state": 2}, {"name": "kept", "state": 1, **MANUAL}], "proj"
    )
    assert [j["name"] for j in doc["jobs"]] == ["kept"]
    assert warnings == [("gone", "state", "skipped: deleted job (state: 2)")]


def test_map_jobs_rejects_nameless_and_bad_project():
    with pytest.raises(DbtCloudImportError, match="name"):
        map_jobs([{"state": 1}], "proj")
    with pytest.raises(DbtCloudImportError, match="project name"):
        map_jobs([], "  ")


def test_spec_example_export_yields_exactly_name_schedule_select():
    # Verbatim example from specs/migration/spec.md: the emitted job carries
    # only name, schedule, and select (target omitted: dev is the default).
    doc, warnings = map_jobs(
        [
            {
                "name": "nightly",
                "triggers": {"schedule": True},
                "schedule": {"cron": "0 3 * * *"},
                "settings": {"target_name": "dev"},
                "execute_steps": ["dbt build --select tag:daily"],
            }
        ],
        "proj",
    )
    assert doc["jobs"] == [{"name": "nightly", "schedule": "0 3 * * *", "select": "tag:daily"}]
    assert warnings == []
    parse_job_spec(doc)


# --- 1.2 schedule mapping ---------------------------------------------------


def test_five_field_cron_passes_through():
    out, warnings = map_one(sched_job(cron="0 3 * * *"))
    assert out["schedule"] == "0 3 * * *"
    assert warnings == []


@pytest.mark.parametrize(
    ("shorthand", "expanded"),
    [
        ("@daily", "0 0 * * *"),
        ("@midnight", "0 0 * * *"),
        ("@hourly", "0 * * * *"),
        ("@weekly", "0 0 * * 0"),
        ("@monthly", "0 0 1 * *"),
        ("@yearly", "0 0 1 1 *"),
    ],
)
def test_at_shorthand_expands(shorthand: str, expanded: str):
    out, _ = map_one(sched_job(cron=shorthand))
    assert out["schedule"] == expanded


def test_days_subset_encodes_day_of_week():
    # Cloud day-numbering convention confirmed against the dbt Cloud API docs
    # via dbt-labs' official Terraform provider schema: "List of days of week
    # as numbers (0 = Sunday, 7 = Saturday)" (pkg/framework/objects/job/schema.go):
    # https://github.com/dbt-labs/terraform-provider-dbtcloud/blob/main/pkg/framework/objects/job/schema.go
    # 0 = Sunday, 1 = Monday, 4 = Thursday; POSIX cron DOW uses the same
    # numbering (0/7 = Sunday), so Cloud days map to the DOW field directly.
    out, warnings = map_one(sched_job(cron="0 3 * * *", days=[1, 4]))
    assert out["schedule"] == "0 3 * * 1,4"
    assert warnings == []


def test_days_full_week_is_star():
    out, _ = map_one(sched_job(cron="0 3 * * 5", days=[0, 1, 2, 3, 4, 5, 6]))
    assert out["schedule"] == "0 3 * * *"


def test_days_absent_keeps_cron_dow():
    out, _ = map_one(sched_job(cron="0 3 * * 5"))
    assert out["schedule"] == "0 3 * * 5"


def test_day_seven_folds_to_sunday_zero():
    # POSIX cron: 0 and 7 both mean Sunday.
    out, _ = map_one(sched_job(cron="0 3 * * *", days=[7, 3]))
    assert out["schedule"] == "0 3 * * 0,3"


def test_unparseable_days_falls_back_to_manual_with_warning():
    out, warnings = map_one(sched_job(cron="0 3 * * *", days=["mon"]))
    assert "schedule" not in out
    assert warnings[0][1] == "schedule"
    assert "unparseable" in warnings[0][2]


def test_disabled_scheduling_is_manual_without_warning():
    job = {
        "name": "manual",
        "triggers": {"schedule": False},
        "schedule": {"cron": "0 3 * * *"},
        "execute_steps": ["dbt build"],
    }
    out, warnings = map_one(job)
    assert "schedule" not in out
    assert warnings == []


def test_absent_schedule_warns_with_schedule_attribute():
    out, warnings = map_one({"name": "n", "triggers": {"schedule": True}})
    assert "schedule" not in out
    assert warnings == [("n", "schedule", "manual: no schedule found (absent cron)")]


@pytest.mark.parametrize("cron", ["0 3 * *", "0 3 * * * *", "@fortnightly", ""])
def test_unparseable_cron_is_manual_with_warning(cron: str):
    out, warnings = map_one(sched_job(cron=cron))
    assert "schedule" not in out
    assert warnings[0][1] == "schedule"
    assert "unparseable cron" in warnings[0][2]


def test_interval_schedule_type_is_manual_with_warning():
    out, warnings = map_one(sched_job(type="interval_cron", cron="0 */5 * * *"))
    assert "schedule" not in out
    assert warnings == [
        ("nightly", "schedule", "manual: schedule type 'interval_cron' is not a cron schedule")
    ]


def test_every_day_type_with_cron_maps():
    out, warnings = map_one(sched_job(type="every_day", cron="0 3 * * *"))
    assert out["schedule"] == "0 3 * * *"
    assert warnings == []


def test_nested_v4_date_strategy_is_read():
    out, _ = map_one(sched_job(date={"type": "days_of_week", "days": [1], "cron": "0 3 * * 0"}))
    assert out["schedule"] == "0 3 * * 1"


def test_non_utc_timezone_warns():
    out, warnings = map_one(sched_job(cron="0 3 * * *", timezone="America/New_York"))
    assert out["schedule"] == "0 3 * * *"
    assert warnings[0][1] == "schedule.timezone"


def test_every_emitted_schedule_passes_jobspec_validation():
    cases = [
        sched_job(cron="0 3 * * *"),
        sched_job(cron="@daily"),
        sched_job(cron="0 3 * * *", days=[1, 4]),
        sched_job(cron="0 3 * * 5", days=[0, 1, 2, 3, 4, 5, 6]),
        sched_job(type="custom_cron", cron="15 4 * * 1"),
    ]
    for job in cases:
        doc, _ = map_jobs([job], "proj")
        assert_valid(doc)
        assert len(doc["jobs"][0]["schedule"].split()) == 5


# --- 1.3 execute_steps parsing (shlex, never executed) ----------------------


def test_select_and_full_refresh_extracted():
    out, _ = map_one({"name": "n", **MANUAL, "execute_steps": ["dbt build --select tag:daily --full-refresh"]})
    assert out["select"] == "tag:daily"
    assert out["full_refresh"] is True


def test_short_and_equals_select_forms():
    out, _ = map_one({"name": "n", **MANUAL, "execute_steps": ["dbt run -s model_a"]})
    assert out["select"] == "model_a"
    out, _ = map_one({"name": "n", **MANUAL, "execute_steps": ["dbt build --select=tag:x"]})
    assert out["select"] == "tag:x"


def test_multi_value_select_joins_with_spaces():
    out, _ = map_one(
        {"name": "n", **MANUAL, "execute_steps": ["dbt build --select tag:a tag:b --full-refresh"]}
    )
    assert out["select"] == "tag:a tag:b"
    assert out["full_refresh"] is True


def test_settings_target_name_maps_and_dev_is_omitted():
    out, _ = map_one({"name": "n", **MANUAL, "settings": {"target_name": "staging"}})
    assert out["target"] == "staging"
    out, _ = map_one({"name": "n", **MANUAL, "settings": {"target_name": "dev"}})
    assert "target" not in out


def test_command_target_wins_over_settings_with_conflict_warning():
    job = {
        "name": "n",
        **MANUAL,
        "settings": {"target_name": "staging"},
        "execute_steps": ["dbt build --target qa"],
    }
    out, warnings = map_one(job)
    assert out["target"] == "qa"
    assert warnings[0][1] == "settings.target_name"
    assert "conflict" in warnings[0][2]
    assert "--target 'qa'" in warnings[0][2]


def test_command_target_equal_to_settings_does_not_warn():
    job = {
        "name": "n",
        **MANUAL,
        "settings": {"target_name": "staging"},
        "execute_steps": ["dbt build --target staging"],
    }
    out, warnings = map_one(job)
    assert out["target"] == "staging"
    assert warnings == []


def test_deps_and_parse_emit_notes():
    _, warnings = map_one({"name": "n", **MANUAL, "execute_steps": ["dbt deps", "dbt parse"]})
    assert len(warnings) == 2
    for w in warnings:
        assert w[1] == "execute_steps"
        assert w[2].startswith("note:")
        assert "ignored" in w[2]


def test_custom_command_warns_naming_the_command():
    _, warnings = map_one({"name": "n", **MANUAL, "execute_steps": ["python cleanup.py"]})
    assert warnings == [
        ("n", "execute_steps", "unsupported: custom command 'python cleanup.py' is not imported")
    ]


def test_first_build_maps_and_later_build_warns():
    job = {
        "name": "n",
        **MANUAL,
        "execute_steps": ["dbt build --select tag:hourly", "dbt run --select tag:daily"],
    }
    out, warnings = map_one(job)
    assert out["select"] == "tag:hourly"
    assert len(warnings) == 1
    assert warnings[0][1] == "execute_steps"
    assert "dbt run --select tag:daily" in warnings[0][2]
    assert "already mapped" in warnings[0][2]


def test_unparseable_step_warns_and_other_dbt_subcommands_warn():
    _, warnings = map_one(
        {"name": "n", **MANUAL, "execute_steps": ['dbt build --select "unclosed', "dbt test"]}
    )
    assert "unparseable" in warnings[0][2]
    assert "dbt test" in warnings[1][2]


def test_malformed_target_flag_warns_without_setting_target():
    out, warnings = map_one({"name": "n", **MANUAL, "execute_steps": ["dbt build --target"]})
    assert "target" not in out
    assert warnings[0][1] == "execute_steps"
    assert "malformed" in warnings[0][2]
