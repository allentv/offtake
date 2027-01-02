"""Apply render path + pool tests (design D3/D4, spec prod-apply).

Split from ``test_airflow_adapter.py`` to keep both files small. No network,
no Airflow install: the render layer produces plain data and store calls are
monkeypatched.
"""

import pytest

from offtake import artifacts
from offtake.artifacts import ArtifactStoreError
from offtake.jobspec import Job
from offtake.orchestrators.airflow import (
    APPLY_POOL_ENV,
    APPLY_POOL_NAME,
    APPROVAL_GATE_TASK,
    APPROVAL_REQUEST_TASK,
    PROD_STATE_FETCH_TASK,
    PROD_STATE_PUBLISH_TASK,
    RUN_SNAPSHOT_TASK,
    fetch_prod_state,
    publish_prod_state,
    render_dag,
)


def _apply_job(**overrides) -> Job:
    return Job(name="ship", target="prod", apply=True, **overrides)


def _render_apply(project="/workspace/project", **overrides):
    definition = render_dag(_apply_job(**overrides), project)
    return {task.task_id: task for task in definition.tasks}, definition


# --- apply render path (design D3) -----------------------------------------


def test_apply_renders_fetch_build_publish_chain():
    # Gated by default (approval_exempt defaults false): record creation,
    # then the gate, ahead of fetch; the chain itself is unchanged.
    tasks, _ = _render_apply()
    assert list(tasks) == [
        APPROVAL_REQUEST_TASK,
        APPROVAL_GATE_TASK,
        PROD_STATE_FETCH_TASK,
        "build",
        PROD_STATE_PUBLISH_TASK,
        RUN_SNAPSHOT_TASK,
    ]
    assert tasks[APPROVAL_REQUEST_TASK].upstream == ()
    assert tasks[APPROVAL_GATE_TASK].upstream == (APPROVAL_REQUEST_TASK,)
    assert tasks[PROD_STATE_FETCH_TASK].upstream == (APPROVAL_GATE_TASK,)
    assert tasks["build"].upstream == (PROD_STATE_FETCH_TASK,)
    assert tasks[PROD_STATE_PUBLISH_TASK].upstream == ("build",)


def test_apply_build_command_is_state_compare_against_prod():
    tasks, _ = _render_apply()
    command = tasks["build"].bash_command
    assert command is not None
    record, build = command.split(" ; ", 1)
    # selection recording chains ahead of the build (add-lineage-blast-radius
    # task 1.4) against the same state dir the build compares against
    assert record.startswith("offtake selection record ")
    assert "--state-dir /tmp/offtake-prod-state/" in record
    assert "--target prod" in record
    assert build.startswith("dbt build ")
    assert "--select state:modified+" in build
    assert "--defer" in build.split()
    assert "--state /tmp/offtake-prod-state/" in build  # filled by fetch step
    assert "--target prod" in build
    assert "--project-dir /workspace/project" in build


def test_apply_build_passes_full_refresh_only_when_configured():
    plain, _ = _render_apply()
    plain_command = plain["build"].bash_command
    assert plain_command is not None
    assert "--full-refresh" not in plain_command.split()
    refreshed, _ = _render_apply(full_refresh=True)
    refreshed_command = refreshed["build"].bash_command
    assert refreshed_command is not None
    assert "--full-refresh" in refreshed_command.split()


def test_non_apply_renders_exactly_as_before(monkeypatch):
    monkeypatch.delenv(APPLY_POOL_ENV, raising=False)
    definition = render_dag(Job(name="n", select="tag:daily", defer=True), "p")
    assert [t.task_id for t in definition.tasks] == ["build", RUN_SNAPSHOT_TASK]
    command = definition.tasks[0].bash_command
    assert command is not None
    assert command.startswith("dbt build ")  # unchanged render path
    assert "--state:modified+" not in command  # no apply semantics leak in
    assert definition.pools == ()


# --- prod state fetch (D3) -------------------------------------------------


def test_missing_prod_manifest_fails_with_actionable_message(tmp_path, monkeypatch):
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "empty-store"))
    tasks, _ = _render_apply(str(tmp_path / "proj"))

    fetch = tasks[PROD_STATE_FETCH_TASK]
    assert fetch.python_callable is not None
    with pytest.raises(RuntimeError, match="no prod manifest at .*seed the prod baseline"):
        fetch.python_callable()  # task fails; never a silent full build


def test_fetch_materializes_local_prod_manifest(tmp_path, monkeypatch):
    root = tmp_path / "store"
    baseline = root / "proj" / "prod"
    baseline.mkdir(parents=True)
    (baseline / "manifest.json").write_text('{"prod": true}')
    state = tmp_path / "state"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))

    fetch_prod_state(str(tmp_path / "proj"), state)

    assert (state / "manifest.json").read_text() == '{"prod": true}'


def test_fetch_reads_d7_prod_key_from_s3_store(tmp_path, monkeypatch):
    (tmp_path / "dbt_project.yml").write_text("name: my_analytics\n")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    seen = {}
    monkeypatch.setattr(
        artifacts,
        "fetch_manifest",
        lambda uri, dest: seen.update(uri=uri) or True,
    )

    fetch_prod_state(str(tmp_path), tmp_path / "state")

    assert seen["uri"] == "s3://store/root/my_analytics/prod"


# --- prod state publish (D3, success-only) ---------------------------------


def test_publish_writes_prod_baseline_on_filesystem_root(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / "target").mkdir(parents=True)
    (proj / "target" / "manifest.json").write_text("{}")
    (proj / "target" / "run_results.json").write_text("{}")
    root = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))

    publish_prod_state(str(proj))

    assert (root / proj.name / "prod" / "manifest.json").is_file()
    assert (root / proj.name / "prod" / "run_results.json").is_file()


def test_publish_uploads_to_d7_prod_key_on_s3_root(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / "target").mkdir(parents=True)
    (proj / "target" / "manifest.json").write_text("{}")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    uris = []
    monkeypatch.setattr(
        artifacts,
        "upload_artifacts",
        lambda target_dir, uri: uris.append(uri) or [f"{uri}/manifest.json"],
    )

    publish_prod_state(str(proj))

    assert uris == [f"s3://store/root/{proj.name}/prod"]


def test_publish_is_success_only_wiring():
    tasks, _ = _render_apply()
    publish = tasks[PROD_STATE_PUBLISH_TASK]
    assert publish.trigger_rule == "all_success"
    assert publish.upstream == ("build",)  # skipped whenever the build fails


def test_publish_task_absent_for_non_apply_jobs():
    definition = render_dag(Job(name="n"), "p")
    assert PROD_STATE_PUBLISH_TASK not in {t.task_id for t in definition.tasks}
    assert PROD_STATE_FETCH_TASK not in {t.task_id for t in definition.tasks}


def test_publish_failure_fails_the_run(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / "target").mkdir(parents=True)  # no manifest.json
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))

    with pytest.raises(ArtifactStoreError, match="no manifest.json"):
        publish_prod_state(str(proj))


# --- apply pool (design D4) ------------------------------------------------


def test_pool_present_only_on_apply_tasks(monkeypatch):
    monkeypatch.delenv(APPLY_POOL_ENV, raising=False)
    tasks, definition = _render_apply()
    # Snapshot, gate, and record creation never hold the slot.
    off_pool = {RUN_SNAPSHOT_TASK, APPROVAL_GATE_TASK, APPROVAL_REQUEST_TASK}
    on_pool = [t for t in definition.tasks if t.task_id not in off_pool]
    assert all(task.pool == APPLY_POOL_NAME for task in on_pool)

    plain = render_dag(Job(name="n", freshness=True, docs_refresh=True), "p")
    assert all(task.pool is None for task in plain.tasks)
    assert all(t.pool == APPLY_POOL_NAME for tid, t in tasks.items() if tid not in off_pool)
    assert tasks[RUN_SNAPSHOT_TASK].pool is None
    assert tasks[APPROVAL_GATE_TASK].pool is None
    assert tasks[APPROVAL_REQUEST_TASK].pool is None


def test_pool_slot_count_from_env_default_one(monkeypatch):
    monkeypatch.delenv(APPLY_POOL_ENV, raising=False)
    _, definition = _render_apply()
    assert definition.pools == ((APPLY_POOL_NAME, 1),)

    monkeypatch.setenv(APPLY_POOL_ENV, "3")
    _, definition = _render_apply()
    assert definition.pools == ((APPLY_POOL_NAME, 3),)


def test_apply_freshness_and_docs_chain_after_publish():
    tasks, _ = _render_apply(freshness=True, docs_refresh=True)
    assert list(tasks) == [
        APPROVAL_REQUEST_TASK,
        APPROVAL_GATE_TASK,
        PROD_STATE_FETCH_TASK,
        "build",
        PROD_STATE_PUBLISH_TASK,
        "freshness",
        "freshness_report",
        "docs_refresh",
        RUN_SNAPSHOT_TASK,
    ]
    assert tasks["freshness"].upstream == (PROD_STATE_PUBLISH_TASK,)
    assert tasks["docs_refresh"].upstream == ("freshness_report",)


def test_apply_tasks_pin_explicit_pool_priority():
    # Design D4 fallback: publish > build > fetch, so a run's fetch can only
    # take the single slot after the previous run published its manifest —
    # otherwise the second apply compares against a stale baseline.
    tasks, _ = _render_apply()
    assert [tasks[t].priority_weight for t in (PROD_STATE_FETCH_TASK, "build", PROD_STATE_PUBLISH_TASK)] == [1, 2, 3]


def test_non_apply_tasks_keep_airflow_priority_defaults():
    definition = render_dag(Job(name="n", freshness=True, docs_refresh=True), "p")
    assert all(task.priority_weight is None for task in definition.tasks)
