"""add-ci-runner-topology 3.4: end-to-end delegated run on a temp artifacts mount.

POST create → worker executes (mocked dbt) → status terminal → the
existing run-snapshot endpoints serve results, artifacts, and blast radius.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from offtake import artifacts, cli, lineage, profiles, worker, worker_store
from offtake.webapi import route_request


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for var in (
        cli.CI_SCHEMA_ENV,
        cli.PROFILES_DIR_ENV,
        cli.STATE_DIR_ENV,
        cli.PROJECT_DIR_ENV,
        cli.TARGET_ENV,
        worker.MOUNT_ENV,
        worker.WORKSPACE_ROOT_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
        profiles.DUCKDB_PATH_ENV,
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    yield
    for var in (cli.CI_SCHEMA_ENV, profiles.DEV_PATH_ENV, profiles.DEV_SCHEMA_ENV):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _fake_state_diff(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lineage, "_dbt_ls", lambda *a, **k: ["model.demo.a"])


@pytest.fixture
def mount(tmp_path: Path) -> Path:
    return tmp_path / "mount"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "manifest.json").write_text("{}")
    monkeypatch.setenv(cli.STATE_DIR_ENV, str(state_dir))
    return state_dir


class DbtRecorder:
    """Mock dbt: records argv, prints, and writes the target artifacts a real build would."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], cwd: Path) -> int:
        self.calls.append(list(args))
        print(f"dbt {' '.join(args)}")
        if args and args[0] == "build":
            target = cwd / "target"
            target.mkdir(exist_ok=True)
            (target / "run_results.json").write_text(
                json.dumps({"results": [{"unique_id": "model.demo.a", "status": "fail", "message": None}]})
            )
            (target / "manifest.json").write_text(
                json.dumps({"metadata": {"project_name": "demo"}, "child_map": {"model.demo.a": ["model.demo.b"]}})
            )
        return 1 if args and args[0] == "build" else 0  # the build fails: the run must end `failed`


def test_end_to_end_create_execute_and_serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mount: Path, state: Path
) -> None:
    monkeypatch.setenv(cli.PROFILES_DIR_ENV, str(tmp_path / "prof"))
    project = tmp_path / "proj"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text("name: demo\nversion: 1.0\n")
    (project / "models" / "a.sql").write_text("select 1 as id\n")

    # --- POST /api/ci/runs: stage run.json + source on the temp mount ---
    encoded, digest = cli._pack_source(project)
    body = json.dumps(
        {"v": 1, "pr": 42, "command": "run", "source": {"data": encoded, "sha256": digest}}
    ).encode()
    status, created = route_request("POST", "/api/ci/runs", mount=mount, body=body)
    assert status == 201, created
    run_id = created["run_id"]
    assert created["schema"] == "offtake_ci_42"
    assert created["status"] == "queued"

    # --- the worker drains the queue (bounded probe injected; no real dbt) ---
    rec = DbtRecorder()
    monkeypatch.setattr(cli, "_run_dbt", rec)
    workspace_root = tmp_path / "workspaces"
    assert worker.run(mount, workspace_root, once=True, probe=lambda: True) == cli.EXIT_OK
    assert [call[0] for call in rec.calls] == ["lint", "deps", "parse", "build"]

    # --- status is terminal with the failure's exit code ---
    status, record = route_request("GET", f"/api/ci/runs/{run_id}", mount=mount)
    assert status == 200
    assert record["status"] == "failed"
    assert record["exit_code"] == 1
    assert record["pr"] == 42
    assert record["schema"] == "offtake_ci_42"
    assert record["started_at"] is not None
    assert record["finished_at"] is not None

    # --- the existing snapshot readers serve the run ---
    status, results = route_request("GET", f"/api/runs/{run_id}/results", mount=mount)
    assert status == 200
    assert results["results"] == [{"unique_id": "model.demo.a", "status": "fail", "message": None}]
    assert "lint" in results["logs"]
    assert "dbt lint" in results["logs"]["lint"]

    status, manifest = route_request("GET", f"/api/runs/{run_id}/artifacts/manifest.json", mount=mount)
    assert status == 200, manifest
    assert manifest["metadata"]["project_name"] == "demo"
    for name in ("run_results.json", "selection.json"):
        status, payload = route_request("GET", f"/api/runs/{run_id}/artifacts/{name}", mount=mount)
        assert status == 200, (name, payload)

    status, blast = route_request("GET", f"/api/runs/{run_id}/blast-radius", mount=mount)
    assert status == 200, blast
    assert blast == {"modified": ["model.demo.a"], "downstream": ["model.demo.b"]}

    # --- source and workspace are gone; the snapshot is what remains ---
    run_dir = mount / "runs" / "ci" / run_id
    assert not (run_dir / "source.tar.gz").exists()
    assert not (workspace_root / run_id).exists()
    assert (run_dir / "run.json").is_file()
    assert (run_dir / "logs").is_dir()


# --- durable-state task 2.3: staging round-trips on both backends -----------


@pytest.mark.parametrize("backend", ["filesystem", "s3"])
def test_staging_round_trips_both_backends_with_worker_read_back(
    backend: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_s3
) -> None:
    root = "s3://runner-bucket/ci-state" if backend == "s3" else str(tmp_path / "store")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, root)

    project = tmp_path / "proj"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text("name: demo\n")
    (project / "models" / "a.sql").write_text("select 1 as id\n")

    # --- ui-api stages the run through the documents helper ---
    encoded, digest = cli._pack_source(project)
    body = json.dumps(
        {"v": 1, "pr": 42, "command": "run", "source": {"data": encoded, "sha256": digest}}
    ).encode()
    status, created = route_request("POST", "/api/ci/runs", body=body)  # no mount seam → env root
    assert status == 201, created
    run_id = created["run_id"]

    # --- the worker reads both staged objects back through its own handle ---
    record = worker_store.read_record(root, run_id)
    assert record is not None
    assert record["status"] == "queued"
    source = worker_store.read_source(root, run_id)
    assert source is not None
    assert source == base64.b64decode(encoded)

    invoked: list[str] = []

    def fake_invoke(record, workspace, *, logs_root, run_id):
        # The source bytes were extracted into the fresh workspace.
        assert (workspace / "dbt_project.yml").is_file()
        assert (workspace / "models" / "a.sql").is_file()
        invoked.append(run_id)
        return cli.EXIT_OK

    snapshots: list[object] = []
    monkeypatch.setattr(worker, "_invoke", fake_invoke)
    monkeypatch.setattr(
        worker, "snapshot_run", lambda **kw: snapshots.append(kw["root"]) or kw["project_dir"]
    )

    assert worker.run(root, tmp_path / "workspaces", once=True, probe=lambda: True) == cli.EXIT_OK
    assert invoked == [run_id]  # claimed and executed exactly once
    assert snapshots == [root]  # snapshot pinned to the same root

    # --- status transition and cleanup landed through the store ---
    status, record = route_request("GET", f"/api/ci/runs/{run_id}")
    assert status == 200
    assert record["status"] == "passed"
    assert record["exit_code"] == 0
    assert worker_store.read_source(root, run_id) is None  # deleted after the snapshot

    # --- the heartbeat went through the store too: topology serves it ---
    status, topology = route_request("GET", "/api/ci/topology")
    assert status == 200
    assert topology["runner_available"] is True
    if backend == "s3":
        assert f"ci-state/runs/ci/{run_id}/run.json" in fake_s3.objects
        assert "ci-state/_ci/worker.json" in fake_s3.objects
    else:
        assert (Path(root) / "runs" / "ci" / run_id / "run.json").is_file()