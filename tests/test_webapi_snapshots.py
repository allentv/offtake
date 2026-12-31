"""Snapshot-backed read endpoints (add-control-plane-ui, task 2.4).

Pure filesystem fixtures under a temp mount — no sockets, no Airflow.
The s3 cases (add-object-store-snapshots D6) seed the in-memory
``fake_s3`` double instead.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from botocore.exceptions import EndpointConnectionError

from offtake import artifacts
from offtake.webapi import ArtifactPayload, route_request

RUN = "nightly__20261229T030000000000"


def _set_s3_root(monkeypatch) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")


def _snapshot(
    mount: Path,
    *,
    run_id: str = RUN,
    dag_id: str = "nightly",
    files: dict[str, str] | None = None,
    logs: dict[str, str] | None = None,
) -> Path:
    snap = mount / "runs" / dag_id / run_id
    snap.mkdir(parents=True)
    for name, body in (files or {}).items():
        (snap / name).write_text(body)
    for task, text in (logs or {}).items():
        task_dir = snap / "logs" / task
        task_dir.mkdir(parents=True)
        (task_dir / "attempt=1.log").write_text(text)
    return mount


# --- GET /api/runs/{id}/results ---------------------------------------------


def test_results_snapshot_hit_returns_nodes_and_step_logs(tmp_path: Path):
    mount = _snapshot(
        tmp_path / "mount",
        files={
            "run_results.json": json.dumps(
                {"results": [{"name": "my_model", "status": "success"}]}
            )
        },
        logs={"build": "dbt build output"},
    )

    status, payload = route_request("GET", f"/api/runs/{RUN}/results", mount=mount)

    assert status == 200
    assert payload["run_id"] == RUN
    assert payload["results"] == [{"name": "my_model", "status": "success"}]
    assert payload["logs"] == {"build": "dbt build output"}


def test_step_log_keys_drop_the_airflow_layout_prefix(tmp_path: Path):
    mount = tmp_path / "mount"
    snap = mount / "runs" / "nightly" / RUN
    task_dir = snap / "logs" / "task_id=build"
    task_dir.mkdir(parents=True)
    (task_dir / "attempt=1.log").write_text("dbt build output")

    status, payload = route_request("GET", f"/api/runs/{RUN}/results", mount=mount)

    assert status == 200
    assert payload["logs"] == {"build": "dbt build output"}


def test_results_snapshot_miss_is_explicit_null(tmp_path: Path):
    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/results", mount=tmp_path / "empty"
    )
    assert status == 200
    assert payload["results"] is None
    assert payload["logs"] is None


def test_results_malformed_json_logs_and_never_500s(tmp_path: Path):
    mount = _snapshot(
        tmp_path / "mount",
        files={"run_results.json": "{not json"},
        logs={"build": "kept anyway"},
    )

    status, payload = route_request("GET", f"/api/runs/{RUN}/results", mount=mount)

    assert status == 200
    assert payload["results"] is None
    assert payload["logs"] == {"build": "kept anyway"}


def test_results_snapshot_without_run_results_still_serves_logs(tmp_path: Path):
    mount = _snapshot(tmp_path / "mount", logs={"build": "partial run"})

    status, payload = route_request("GET", f"/api/runs/{RUN}/results", mount=mount)

    assert status == 200
    assert payload["results"] is None
    assert payload["logs"] == {"build": "partial run"}


def test_run_id_cannot_escape_the_mount(tmp_path: Path):
    mount = _snapshot(tmp_path / "mount")
    # Decoy reachable only through a '..' traversal of the run id.
    (mount / "runs" / "run_results.json").write_text('{"results": [{"name": "leak"}]}')

    for target in (
        "/api/runs/../results",
        "/api/runs/x%2F..%2F..%2Fsecret/results",
    ):
        status, payload = route_request("GET", target, mount=mount)
        assert status == 200
        assert payload["results"] is None


# --- GET /api/runs/{id}/artifacts/{name} ------------------------------------


def test_artifact_serves_allowlisted_manifest_as_download(tmp_path: Path):
    mount = _snapshot(tmp_path / "mount", files={"manifest.json": '{"nodes": {"a": 1}}'})

    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/artifacts/manifest.json", mount=mount
    )

    assert status == 200
    assert payload == {"nodes": {"a": 1}}
    # Carries the filename the handler turns into Content-Disposition: attachment.
    assert isinstance(payload, ArtifactPayload)


def test_artifact_allowlist_rejects_unknown_and_traversal_names(tmp_path: Path):
    mount = _snapshot(
        tmp_path / "mount", files={"sources.json": "{}", "run_results.json": "{}"}
    )

    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/artifacts/sources.json", mount=mount
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"

    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/artifacts/..%2Frun_results.json", mount=mount
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_artifact_missing_file_is_404(tmp_path: Path):
    mount = _snapshot(tmp_path / "mount")  # no manifest.json
    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/artifacts/manifest.json", mount=mount
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_artifact_missing_snapshot_is_404(tmp_path: Path):
    status, payload = route_request(
        "GET", "/api/runs/ghost__1/artifacts/manifest.json", mount=tmp_path / "empty"
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_artifact_malformed_json_is_404_not_500(tmp_path: Path):
    mount = _snapshot(tmp_path / "mount", files={"manifest.json": "{oops"})
    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/artifacts/manifest.json", mount=mount
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_artifact_wrong_method_is_405(tmp_path: Path):
    status, payload = route_request(
        "POST", f"/api/runs/{RUN}/artifacts/manifest.json", mount=tmp_path / "empty"
    )
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


# --- GET /api/freshness ------------------------------------------------------


def test_freshness_returns_latest_snapshot_across_dags(tmp_path: Path):
    mount = tmp_path / "mount"
    old = _snapshot(
        mount,
        run_id="run-old",
        dag_id="nightly",
        files={"freshness.json": json.dumps({"results": [{"status": "pass"}]})},
    )
    new = _snapshot(
        mount,
        run_id="run-new",
        dag_id="ship",
        files={"freshness.json": json.dumps({"results": [{"status": "warn"}]})},
    )
    old_time, new_time = 1_700_000_000, 1_700_000_100
    os.utime(old / "runs" / "nightly" / "run-old" / "freshness.json", (old_time, old_time))
    os.utime(new / "runs" / "ship" / "run-new" / "freshness.json", (new_time, new_time))

    status, payload = route_request("GET", "/api/freshness", mount=mount)

    assert status == 200
    assert payload["results"] == [{"status": "warn"}]
    assert payload["produced_at"] == datetime.fromtimestamp(new_time, tz=UTC).isoformat()


def test_freshness_absent_is_explicit_null(tmp_path: Path):
    status, payload = route_request("GET", "/api/freshness", mount=tmp_path / "empty")
    assert status == 200
    assert payload == {"produced_at": None, "results": None}


def test_freshness_malformed_never_500s(tmp_path: Path):
    mount = _snapshot(tmp_path / "mount", files={"freshness.json": "{broken"})
    status, payload = route_request("GET", "/api/freshness", mount=mount)
    assert status == 200
    assert payload["produced_at"] is None
    assert payload["results"] is None


def test_freshness_wrong_shape_is_null(tmp_path: Path):
    mount = _snapshot(
        tmp_path / "mount", files={"freshness.json": json.dumps({"metadata": {}})}
    )
    status, payload = route_request("GET", "/api/freshness", mount=mount)
    assert status == 200
    assert payload["results"] is None


def test_freshness_accepts_top_level_results_list(tmp_path: Path):
    # dbt-oss may write the entries at the top level (same tolerance the
    # freshness report step applies).
    mount = _snapshot(
        tmp_path / "mount", files={"freshness.json": json.dumps([{"name": "src"}])}
    )
    status, payload = route_request("GET", "/api/freshness", mount=mount)
    assert status == 200
    assert payload["results"] == [{"name": "src"}]
    assert payload["produced_at"] is not None


def test_freshness_wrong_method_is_405(tmp_path: Path):
    status, payload = route_request("POST", "/api/freshness", mount=tmp_path)
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


# --- s3-backed serving (add-object-store-snapshots D2/D3/D6) ----------------


def test_results_s3_snapshot_serves_results_and_step_logs(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)
    stamp = datetime(2026, 6, 1, tzinfo=UTC)
    base = f"root/runs/nightly/{RUN}"
    fake_s3.objects[f"{base}/run_results.json"] = (
        json.dumps({"results": [{"name": "my_model", "status": "success"}]}),
        stamp,
    )
    # Two attempts: the newest by LastModified wins (design D3).
    fake_s3.objects[f"{base}/logs/task_id=build/attempt=1.log"] = ("old output", stamp)
    fake_s3.objects[f"{base}/logs/task_id=build/attempt=2.log"] = (
        "dbt build output",
        datetime(2026, 6, 2, tzinfo=UTC),
    )

    status, payload = route_request("GET", f"/api/runs/{RUN}/results")

    assert status == 200
    assert payload["results"] == [{"name": "my_model", "status": "success"}]
    assert payload["logs"] == {"build": "dbt build output"}


def test_results_s3_absent_is_explicit_null(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)

    status, payload = route_request("GET", f"/api/runs/{RUN}/results")

    assert status == 200
    assert payload["results"] is None
    assert payload["logs"] is None


def test_artifact_s3_serves_allowlisted_manifest(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)
    fake_s3.objects[f"root/runs/nightly/{RUN}/manifest.json"] = (
        '{"nodes": {"a": 1}}',
        datetime(2026, 6, 1, tzinfo=UTC),
    )

    status, payload = route_request(
        "GET", f"/api/runs/{RUN}/artifacts/manifest.json"
    )

    assert status == 200
    assert payload == {"nodes": {"a": 1}}
    assert isinstance(payload, ArtifactPayload)


def test_freshness_s3_serves_latest_by_last_modified(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)
    fake_s3.objects["root/runs/nightly/run-old/freshness.json"] = (
        json.dumps({"results": [{"status": "pass"}]}),
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    newer = datetime(2026, 6, 1, tzinfo=UTC)
    fake_s3.objects["root/runs/ship/run-new/freshness.json"] = (
        json.dumps({"results": [{"status": "warn"}]}),
        newer,
    )

    status, payload = route_request("GET", "/api/freshness")

    assert status == 200
    assert payload["results"] == [{"status": "warn"}]
    assert payload["produced_at"] == newer.isoformat()


def test_run_read_connectivity_is_store_unavailable(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")

    status, payload = route_request("GET", f"/api/runs/{RUN}/results")

    assert status == 503
    assert payload["error"]["code"] == "store_unavailable"
