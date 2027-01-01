"""End-to-end strict-validation proof for the dbt Cloud importer (add-dbcloud-import 2.4).

A fixture export exercising EVERY attribute named in the spec's mapping
table (specs/migration/spec.md) must import to a file ``load_job_spec``
accepts, where every fixture attribute is covered by an emitted v1 key, an
actual warning naming it, or the registry classes from
``attribute_classes()``. Remove an attribute from both the emitted and the
warned path (and the registry) and these assertions fail — no silent drops.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

import yaml

from offtake import cli
from offtake.dbtcloud_import import attribute_classes
from offtake.jobspec import load_job_spec

WARNING_LINE_RE = re.compile(
    r"^offtake: warning: job '(?P<job>[^']+)': (?P<attr>[^:]+): (?P<outcome>.+)$"
)

# jobspec v1 per-job known keys (mirror of parse_job_spec's allowlist).
V1_JOB_KEYS = {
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

# Every attribute named by the spec's mapping table, in fixture spelling
# (nested names dotted). Flat names may also be covered by a dotted registry
# entry or vice versa — _covered() matches either direction.
FIXTURE_ATTRIBUTES = {
    # identity + mapping drivers
    "name",
    "state",
    "schedule",
    "schedule.type",
    "schedule.cron",
    "schedule.days",
    "schedule.interval",
    "schedule.time",
    "triggers",
    "triggers.schedule",
    "triggers.webhook",
    "triggers.pull_request",
    "triggers.merge",
    "settings",
    "settings.target_name",
    "settings.threads",
    "execute_steps",
    "generate_docs",
    "run_compare_changes",
    "compare_changes_flags",
    "deferring_job_definition_id",
    "deferring_environment_id",
    # warned classes named by the spec
    "description",
    "environment_id",
    "run_lint",
    "notifications",
    "execution",
    # ignored metadata — pinned as exactly these (timestamps included)
    "id",
    "account_id",
    "project_id",
    "job_type",
    "dbt_version",
    "created_at",
    "updated_at",
}

# Spec-mandated warned attributes: must each appear in an actual warning.
MUST_WARN = {
    "settings.threads",
    "environment_id",
    "notifications",
    "execution",
    "run_lint",
    "description",
    "compare_changes_flags",
    "triggers.webhook",
    "schedule",  # interval job: unparseable/non-cron schedule warns
}

IGNORED_PINNED = {"id", "account_id", "project_id", "job_type", "dbt_version", "created_at", "updated_at"}

FIXTURE_JOBS = [
    {  # fully loaded scheduled job: mapped flags + warned noise + pinned metadata
        "name": "nightly",
        "state": 1,
        "id": 101,
        "account_id": 7,
        "project_id": 42,
        "job_type": "daily_job",
        "dbt_version": "1.7.0",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "description": "nightly model build",
        "triggers": {"schedule": True, "webhook": False, "pull_request": False, "merge": False},
        "schedule": {"type": "custom_cron", "cron": "0 3 * * *", "days": [0, 1, 2, 3, 4]},
        "settings": {"target_name": "qa", "threads": 4},
        "execute_steps": ["dbt deps", "dbt build --select tag:daily --full-refresh"],
        "generate_docs": True,
        "environment_id": 11,
        "run_lint": True,
        "notifications": [{"uuid": "n1", "type": "slack"}],
        "execution": {"timeout": 900},
    },
    {  # deferral cluster → defer: true + compare_changes_flags warning
        "name": "ci_compare",
        "state": 1,
        "triggers": {"schedule": False},
        "run_compare_changes": True,
        "compare_changes_flags": {"code": "state:modified+"},
        "deferring_job_definition_id": 7,
        "deferring_environment_id": 3,
        "execute_steps": ["dbt build --select state:modified+"],
    },
    {  # prod target → apply: true, select dropped with warnings
        "name": "prod_apply",
        "state": 1,
        "triggers": {"schedule": True},
        "schedule": {"type": "custom_cron", "cron": "0 6 * * *"},
        "settings": {"target_name": "prod"},
        "execute_steps": ["dbt build --select tag:nightly"],
    },
    {  # non-cron schedule type → manual-only + schedule warning
        "name": "interval",
        "state": 1,
        "triggers": {"schedule": True},
        "schedule": {"type": "interval_cron", "interval": 3600, "time": {"hour": 2, "minute": 0}},
        "execute_steps": ["dbt run --select tag:hourly"],
    },
    {  # deleted job: skipped with a warning, carries only shared attributes
        "name": "old_job",
        "state": 2,
    },
]


def _covered(attr: str, pool: set[str]) -> bool:
    """Match an attribute against a name pool, tolerating granularity and the
    registry's ``triggers.*`` glob: 'settings' covers 'settings.threads' and
    vice versa, and 'triggers.*' covers 'triggers.webhook'."""
    return any(
        s == attr
        or fnmatch.fnmatch(attr, s)
        or s.startswith(attr + ".")
        or attr.startswith(s + ".")
        for s in pool
    )


def _run_import(tmp_path: Path) -> tuple[int, Path]:
    project = tmp_path / "project"
    project.mkdir()
    export = tmp_path / "export.json"
    export.write_text(json.dumps({"jobs": FIXTURE_JOBS}))
    out = project / "offtake.jobs.yml"
    rc = cli.main(
        ["import", "dbt-cloud-jobs", "--project", str(project), "--file", str(export)]
    )
    return rc, out


def test_e2e_every_spec_attribute_is_visible(tmp_path, capfd):
    rc, out = _run_import(tmp_path)
    assert rc == cli.EXIT_OK
    err = capfd.readouterr().err

    # 1. Strict validation: the emitted file is accepted by the reader.
    load_job_spec(out)
    raw = yaml.safe_load(out.read_text())
    emitted: set[str] = set()
    for job in raw["jobs"]:
        emitted |= set(job)
    # 2. Only v1-known keys were emitted.
    assert emitted <= V1_JOB_KEYS, emitted - V1_JOB_KEYS

    # 3. Actual warnings, parsed from the pinned line format.
    warned: set[str] = set()
    warned_jobs: set[str] = set()
    for line in err.splitlines():
        if not line.startswith("offtake: warning:"):
            continue
        m = WARNING_LINE_RE.match(line)
        assert m, f"warning line off format: {line!r}"
        warned_jobs.add(m.group("job"))
        warned.add(m.group("attr"))

    # 4. Registry side: attribute_classes() partitions mapped/ignored/warned.
    classes = attribute_classes()
    assert set(classes) == {"mapped", "ignored", "warned"}
    ignored = set(classes["ignored"])
    mapped = set(classes["mapped"])
    registry = ignored | mapped | set(classes["warned"])
    assert IGNORED_PINNED <= ignored, ignored

    # 5. The core proof: every fixture attribute is covered by the union of
    #    emitted keys, actual warnings, and the registry's mapped/ignored
    #    classes — remove it from both paths and this set-difference is non-empty.
    covered_pool = emitted | warned | ignored | mapped
    missing = {a for a in FIXTURE_ATTRIBUTES if not _covered(a, covered_pool)}
    assert not missing, f"attributes silently dropped from every path: {sorted(missing)}"

    # Registry cross-check: each fixture attribute is classified (or pass-through emitted).
    unclassified = {
        a for a in FIXTURE_ATTRIBUTES if a not in emitted and not _covered(a, registry)
    }
    assert not unclassified, f"attributes outside the registry classes: {sorted(unclassified)}"

    # No phantom warnings: every warning names a fixture attribute or a v1
    # output key (derived warnings like the prod 'apply'/'select' decisions).
    for attr in warned:
        assert _covered(attr, FIXTURE_ATTRIBUTES) or attr in V1_JOB_KEYS, (
            f"warning names a non-fixture attribute {attr}"
        )

    # Spec-mandated warn class actually warned (not silently ignored).
    for attr in MUST_WARN:
        assert any(_covered(attr, {w}) for w in warned), f"expected a warning naming {attr}"

    # The deleted job is skipped visibly, and the prod job is visibly warned.
    assert "old_job" in warned_jobs
    assert "prod_apply" in warned_jobs
