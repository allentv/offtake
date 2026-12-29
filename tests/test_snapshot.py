"""Per-run snapshot copies + render wiring (add-control-plane-ui, design D4).

No Airflow and no sockets: ``snapshot_run`` is plain file copying, and the
render layer produces plain data.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from offtake.jobspec import Job
from offtake.orchestrators.airflow import RUN_SNAPSHOT_TASK, render_dag
from offtake.snapshot import find_run_logs, snapshot_run

DAG = "nightly"
RUN = "nightly__20261229T000000"


def _project_with(tmp_path: Path, files: dict[str, str]) -> Path:
    project = tmp_path / "project"
    (project / "target").mkdir(parents=True)
    for name, body in files.items():
        (project / "target" / name).write_text(body)
    return project


def _run_logs(tmp_path: Path, layout: str) -> Path:
    root = tmp_path / "logs"
    dag_dir = root / (f"dag_id={DAG}" if layout == "prefixed" else DAG)
    run_dir = dag_dir / (f"run_id={RUN}" if layout == "prefixed" else RUN)
    log = run_dir / "build" / "attempt=1.log"
    log.parent.mkdir(parents=True)
    log.write_text("dbt build output")
    return root


# --- snapshot_run copies -----------------------------------------------------


def test_snapshot_copies_results_manifest_freshness_and_logs(tmp_path: Path):
    project = _project_with(
        tmp_path,
        {
            "run_results.json": '{"results": []}',
            "manifest.json": '{"nodes": {}}',
            "freshness.json": '{"results": []}',
        },
    )

    dest = snapshot_run(
        project,
        dag_id=DAG,
        run_id=RUN,
        freshness=True,
        mount=tmp_path / "mount",
        logs_root=_run_logs(tmp_path, "prefixed"),
    )

    assert dest == tmp_path / "mount" / "runs" / DAG / RUN
    assert (dest / "run_results.json").read_text() == '{"results": []}'
    assert (dest / "manifest.json").read_text() == '{"nodes": {}}'
    assert (dest / "freshness.json").is_file()
    assert (dest / "logs" / "build" / "attempt=1.log").read_text() == "dbt build output"


def test_missing_optional_files_tolerated(tmp_path: Path):
    # Failed/aborted run: nothing in target/, no logs flushed yet.
    project = _project_with(tmp_path, {})
    dest = snapshot_run(
        project,
        dag_id=DAG,
        run_id=RUN,
        mount=tmp_path / "mount",
        logs_root=tmp_path / "no-logs",
    )
    assert dest.is_dir()
    assert list(dest.iterdir()) == []


def test_snapshot_copies_selection_when_present(tmp_path: Path):
    body = '{"modified": ["model.p.a"], "modified_downstream": ["model.p.a", "model.p.b"]}'
    project = _project_with(tmp_path, {"selection.json": body})

    dest = snapshot_run(
        project, dag_id=DAG, run_id=RUN, mount=tmp_path / "mount"
    )

    assert (dest / "selection.json").read_text() == body


def test_snapshot_without_selection_succeeds(tmp_path: Path):
    # Full build: no selection.json in target/ — the snapshot just skips it.
    project = _project_with(tmp_path, {"manifest.json": '{"nodes": {}}'})

    dest = snapshot_run(
        project, dag_id=DAG, run_id=RUN, mount=tmp_path / "mount"
    )

    assert not (dest / "selection.json").exists()


def test_stale_freshness_file_excluded_for_non_freshness_jobs(tmp_path: Path):
    # target/ is shared: a non-freshness run must not snapshot another run's
    # leftover freshness.json.
    project = _project_with(
        tmp_path, {"run_results.json": "{}", "freshness.json": '{"stale": true}'}
    )
    dest = snapshot_run(
        project,
        dag_id=DAG,
        run_id=RUN,
        freshness=False,
        mount=tmp_path / "mount",
        logs_root=tmp_path / "logs",
    )
    assert (dest / "run_results.json").is_file()
    assert not (dest / "freshness.json").exists()


@pytest.mark.parametrize("layout", ["prefixed", "plain"])
def test_find_run_logs_accepts_both_airflow_layouts(tmp_path: Path, layout: str):
    found = find_run_logs(_run_logs(tmp_path, layout), DAG, RUN)
    assert found is not None
    assert (found / "build" / "attempt=1.log").is_file()


def test_find_run_logs_missing_root_returns_none(tmp_path: Path):
    assert find_run_logs(tmp_path / "absent", DAG, RUN) is None


# --- render wiring: the snapshot runs on every outcome -----------------------


@pytest.mark.parametrize(
    "job",
    [
        Job(name="n"),
        Job(name="n", freshness=True, docs_refresh=True),
        Job(name="ship", target="prod", apply=True, freshness=True),
    ],
)
def test_every_chain_ends_with_all_done_snapshot(job: Job):
    # all_done is what invokes the snapshot on both paths: it fires after the
    # chain finishes on success AND on failure (or skip), plain and apply alike.
    definition = render_dag(job, "p")
    snapshot = definition.tasks[-1]
    assert snapshot.task_id == RUN_SNAPSHOT_TASK
    assert snapshot.trigger_rule == "all_done"
    assert snapshot.upstream == (definition.tasks[-2].task_id,)
    assert snapshot.pool is None  # never holds the prod-write slot
    assert snapshot.python_callable is not None
    assert snapshot.on_failure_callback is not None
    # Failure propagation must fail fast: no retry backoff before the run's
    # terminal failed state lands.
    assert snapshot.retries == 0


class _FakeDagRun:
    """The one DagRun API the snapshot callable uses (no Airflow)."""

    def __init__(self, states: dict[str, str]):
        self._states = states

    def get_task_instances(self):
        return [SimpleNamespace(task_id=task, state=state) for task, state in self._states.items()]


def _snapshot_callable_for(monkeypatch, job: Job):
    captured: dict = {}

    def fake_snapshot(project, *, dag_id, run_id, freshness=False):
        captured.update(project=project, dag_id=dag_id, run_id=run_id, freshness=freshness)

    monkeypatch.setattr("offtake.orchestrators.airflow.snapshot_run", fake_snapshot)
    snapshot = render_dag(job, "/workspace/project").tasks[-1].python_callable
    assert snapshot is not None
    return snapshot, captured


def test_snapshot_callable_receives_run_context(monkeypatch):
    snapshot, captured = _snapshot_callable_for(monkeypatch, Job(name="n", freshness=True))
    snapshot(run_id=RUN, dag_run=_FakeDagRun({"build": "success", "snapshot_run": "success"}))

    assert captured == {
        "project": "/workspace/project",
        "dag_id": "n",
        "run_id": RUN,
        "freshness": True,
    }


def test_snapshot_callable_fails_the_run_when_the_chain_failed(monkeypatch):
    # Airflow 2.10 reads the terminal run state from the leaf (this task)
    # alone — so an upstream failure must surface here or the run would
    # report success (orchestration spec: failed runs show `failed`).
    snapshot, captured = _snapshot_callable_for(monkeypatch, Job(name="n"))
    dag_run = _FakeDagRun(
        {
            "build": "failed",
            "freshness": "upstream_failed",
            "freshness_report": "upstream_failed",
            "snapshot_run": "running",
        }
    )

    with pytest.raises(RuntimeError, match="build, freshness"):
        snapshot(run_id=RUN, dag_run=dag_run)

    assert captured["run_id"] == RUN  # the snapshot itself still ran first


def test_snapshot_callable_ignores_its_own_state(monkeypatch):
    snapshot, _captured = _snapshot_callable_for(monkeypatch, Job(name="n"))
    dag_run = _FakeDagRun({"build": "success", "snapshot_run": "failed"})

    snapshot(run_id=RUN, dag_run=dag_run)  # no raise: only the leaf's own state
