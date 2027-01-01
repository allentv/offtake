"""Output-side tests for the dbt Cloud importer: deferral/docs/prod mapping,
deterministic serialization, warning order, and the registry-mirror check
(add-dbcloud-import 1.4, 1.5, design D2)."""

import re
from pathlib import Path

from test_dbtcloud_import import MANUAL, map_one

from offtake.dbtcloud_import import (
    attribute_classes,
    dump_document,
    format_warning,
    map_jobs,
)
from offtake.jobspec import parse_job_spec

# --- 1.4 deferral, docs, prod ----------------------------------------------


def test_run_compare_changes_maps_to_defer_with_warning():
    out, warnings = map_one({"name": "ci", **MANUAL, "run_compare_changes": True})
    assert out["defer"] is True
    assert warnings == [
        ("ci", "compare_changes_flags", "not imported: Offtake CI always builds state:modified+")
    ]


def test_deferring_ids_map_to_defer_with_single_warning():
    job = {
        "name": "ci",
        **MANUAL,
        "run_compare_changes": False,
        "deferring_job_definition_id": 12,
        "deferring_environment_id": 34,
    }
    out, warnings = map_one(job)
    assert out["defer"] is True
    assert len(warnings) == 1
    assert warnings[0][1] == "compare_changes_flags"


def test_no_defer_without_triggers():
    out, warnings = map_one(
        {"name": "n", **MANUAL, "run_compare_changes": False, "deferring_job_definition_id": None}
    )
    assert "defer" not in out
    assert warnings == []


def test_generate_docs_maps_to_docs_refresh():
    out, warnings = map_one({"name": "n", **MANUAL, "generate_docs": True})
    assert out["docs_refresh"] is True
    assert warnings == []
    out, _ = map_one({"name": "n", **MANUAL, "generate_docs": False})
    assert "docs_refresh" not in out


def test_prod_target_becomes_apply_and_drops_select():
    job = {
        "name": "prodjob",
        **MANUAL,
        "settings": {"target_name": "prod"},
        "execute_steps": ["dbt build --select tag:nightly"],
    }
    out, warnings = map_one(job)
    assert out["target"] == "prod"
    assert out["apply"] is True
    assert "select" not in out
    assert [w[1] for w in warnings] == ["apply", "select"]
    assert "prod-apply" in warnings[0][2]
    assert "state:modified+" in warnings[1][2]
    doc, _ = map_jobs([job], "proj")
    parse_job_spec(doc)  # prod <=> apply pairing holds


def test_prod_without_select_only_warns_apply():
    job = {"name": "p", **MANUAL, "settings": {"target_name": "prod"}}
    out, warnings = map_one(job)
    assert out == {"name": "p", "target": "prod", "apply": True}
    assert [w[1] for w in warnings] == ["apply"]
    doc, _ = map_jobs([job], "proj")
    parse_job_spec(doc)


def test_command_flag_prod_target_also_applies():
    job = {"name": "p", **MANUAL, "execute_steps": ["dbt build --target prod --select a"]}
    out, warnings = map_one(job)
    assert out["apply"] is True
    assert "select" not in out
    assert [w[1] for w in warnings] == ["apply", "select"]


def test_non_prod_target_keeps_select_without_apply():
    out, warnings = map_one(
        {
            "name": "n",
            **MANUAL,
            "settings": {"target_name": "staging"},
            "execute_steps": ["dbt build -s a"],
        }
    )
    assert out["target"] == "staging"
    assert out["select"] == "a"
    assert "apply" not in out
    assert warnings == []


# --- 1.5 serialization and warning order ------------------------------------


def test_dump_document_is_byte_stable_across_runs():
    jobs = [
        {
            "name": "rich",
            "triggers": {"schedule": True, "github_webhook": True},
            "schedule": {"cron": "@daily"},
            "settings": {"target_name": "dev", "threads": 2},
            "execute_steps": ["dbt build --select tag:a"],
            "zebra_future_attr": 1,
        }
    ]
    first = dump_document(map_jobs(jobs, "proj")[0])
    second = dump_document(map_jobs(jobs, "proj")[0])
    assert first.encode() == second.encode()
    assert first.endswith("\n")


def test_document_key_order_is_version_project_jobs():
    doc, _ = map_jobs([{"name": "n"}], "proj")
    assert list(doc) == ["version", "project", "jobs"]
    assert doc["version"] == 1


def test_format_warning_exact_format():
    assert (
        format_warning("nightly", "settings.threads", "boom")
        == "offtake: warning: job 'nightly': settings.threads: boom"
    )


def test_multi_warning_job_warns_in_stable_registry_order():
    job = {
        "name": "rich",
        "state": 1,
        "id": 9,
        "account_id": 3,
        "created_at": "2026-01-01T00:00:00Z",
        "triggers": {"schedule": True, "github_webhook": True, "on_merge": False},
        "schedule": {"type": "interval_cron", "cron": "* * * * *"},
        "settings": {"target_name": "dev", "threads": 4},
        "execute_steps": [
            "dbt deps",
            "python cleanup.py",
            "dbt build --select tag:hourly",
            "dbt run --select tag:daily",
        ],
        "description": "nightly build",
        "environment_id": 123,
        "execution": {"timeout_seconds": 1800},
        "notifications": [{"type": "email"}],
        "run_lint": True,
        "some_future_field": 1,
    }
    _, warnings = map_jobs([job], "proj")
    assert warnings == [
        ("rich", "schedule", "manual: schedule type 'interval_cron' is not a cron schedule"),
        ("rich", "triggers.github_webhook", "unsupported: trigger wiring is not imported"),
        ("rich", "triggers.on_merge", "unsupported: trigger wiring is not imported"),
        ("rich", "settings.threads", "unsupported: thread count is not imported (dbt project default applies)"),
        ("rich", "execute_steps", "note: 'dbt deps' is ignored (informational dbt command)"),
        ("rich", "execute_steps", "unsupported: custom command 'python cleanup.py' is not imported"),
        (
            "rich",
            "execute_steps",
            "unsupported: 'dbt run --select tag:daily' is not imported (a dbt command was already mapped)",
        ),
        ("rich", "description", "unsupported: description is not imported"),
        ("rich", "environment_id", "not imported: environment reference — migrate the environment manually"),
        ("rich", "execution", "unsupported: execution settings are not imported"),
        ("rich", "notifications", "unsupported: notification settings are not imported"),
        ("rich", "run_lint", "unsupported: lint configuration is not imported"),
        ("rich", "some_future_field", "unsupported: not imported (unrecognized attribute)"),
    ]


# --- attribute classes + registry-mirror test (design D2) ------------------

NON_INPUT_IDENTIFIERS = {
    # emitted document/job keys, not Cloud input attributes
    "version",
    "project",
    "jobs",
    "select",
    "target",
    "full_refresh",
    "defer",
    "docs_refresh",
    "apply",
    # example values and job names used in prose
    "dev",
    "prod",
    "nightly",
    "local",  # from `local-check` in the merge requirement
    # schedule type value, not an attribute name
    "interval_cron",
    # files and functions
    "dbt_project.yml",
    "manifest.json",
    "offtake.jobs.yml",
    "parse_job_spec",
}


def test_attribute_classes_shape_and_pinned_ignored_set():
    classes = attribute_classes()
    assert set(classes) == {"mapped", "ignored", "warned"}
    assert set(classes["ignored"]) == {
        "id",
        "account_id",
        "project_id",
        "job_type",
        "dbt_version",
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
    }
    assert "settings.threads" in classes["warned"]
    assert "triggers.*" in classes["warned"]  # glob: every triggers entry except schedule


def test_registry_mirrors_spec_attribute_classes():
    """Every attribute the spec names must be mapped, ignored, or warned —
    none may fall into the importer's catch-all. Formulation: identifiers
    extracted from the delta spec's backticked spans (plus `attr: value`
    forms), with an explicit non-input exempt set; the test fails when the
    spec names an attribute no class covers."""
    root = Path(__file__).resolve().parents[1]
    candidates = [
        root / "openspec/changes/add-dbcloud-import/specs/migration/spec.md",
        root / "openspec/specs/migration/spec.md",  # after archive
    ]
    spec_path = next((p for p in candidates if p.exists()), None)
    assert spec_path is not None, f"migration spec not found in {candidates}"
    text = spec_path.read_text()
    identifiers: set[str] = set()
    for span in re.findall(r"`([^`\n]+)`", text):
        if " " in span:
            match = re.match(r"([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*):\s", span)
        elif span.startswith("-"):
            match = None
        else:
            match = re.match(r"([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*)", span)
        if match:
            identifiers.add(match.group(1))
    assert identifiers, "spec extraction produced nothing — regex needs updating"
    classes = attribute_classes()
    classified = set(classes["mapped"]) | set(classes["ignored"]) | set(classes["warned"])
    unclassified = identifiers - classified - NON_INPUT_IDENTIFIERS
    assert not unclassified, f"spec attributes in no registry class: {sorted(unclassified)}"
