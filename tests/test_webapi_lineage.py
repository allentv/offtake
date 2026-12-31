"""Lineage + blast-radius endpoints (add-lineage-blast-radius, design D2).

Pure ``route_request`` tests over a temp mount — no sockets, no Airflow.
The s3 cases (add-object-store-snapshots D6) seed ``fake_s3`` instead.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from offtake import artifacts
from offtake.webapi import PROJECT_DIR_ENV, route_request

RUN = "ship__20261229T000000"

MANIFEST = {
    "nodes": {
        "model.proj.orders": {
            "resource_type": "model",
            "name": "orders",
            "original_file_path": "models/orders.sql",
            "config": {"materialized": "table"},
            "description": "Order facts.",
        },
        "model.proj.customers": {
            "resource_type": "model",
            "name": "customers",
            "original_file_path": "models/customers.sql",
            "config": {"materialized": "view"},
            "description": "",
        },
    },
    "sources": {
        "source.proj.raw.orders": {
            "resource_type": "source",
            "name": "orders",
            "original_file_path": "models/sources.yml",
        },
    },
    "exposures": {
        "exposure.proj.dashboard": {
            "resource_type": "exposure",
            "name": "dashboard",
            "original_file_path": "models/dash.yml",
        },
    },
    "child_map": {
        "source.proj.raw.orders": ["model.proj.orders"],
        "model.proj.orders": ["model.proj.customers", "exposure.proj.dashboard"],
    },
}

SELECTION = {
    "modified": ["model.proj.orders"],
    "modified_downstream": ["model.proj.orders", "model.proj.customers"],
}


@pytest.fixture
def mount(tmp_path: Path) -> Path:
    snapshot = tmp_path / "mount" / "runs" / "ship" / RUN
    snapshot.mkdir(parents=True)
    (snapshot / "manifest.json").write_text(json.dumps(MANIFEST))
    (snapshot / "selection.json").write_text(json.dumps(SELECTION))
    return tmp_path / "mount"


def _get(path: str, mount: Path):
    return route_request("GET", path, mount=mount)


# --- GET /api/lineage ---------------------------------------------------------


def test_lineage_returns_stripped_graph(mount: Path):
    status, payload = _get("/api/lineage", mount)

    assert status == 200
    assert set(payload) == {"nodes", "edges"}
    by_id = {node["id"]: node for node in payload["nodes"]}
    assert set(by_id) == set(MANIFEST["nodes"]) | set(MANIFEST["sources"]) | set(MANIFEST["exposures"])
    assert by_id["model.proj.orders"]["materialization"] == "table"
    assert by_id["exposure.proj.dashboard"]["resource_type"] == "exposure"
    # parent -> child, from the manifest's child relations
    assert ["model.proj.orders", "model.proj.customers"] in payload["edges"]


def test_lineage_falls_back_to_artifact_store_manifest(tmp_path, monkeypatch, mount: Path):
    root = tmp_path / "store"
    stored = root / "proj" / "prod" / "manifest.json"
    stored.parent.mkdir(parents=True)
    stored.write_text(json.dumps(MANIFEST))
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    (project_dir / "dbt_project.yml").write_text("name: proj\n")
    monkeypatch.setenv(PROJECT_DIR_ENV, str(project_dir))

    status, payload = _get("/api/lineage", tmp_path / "no-runs")

    assert status == 200
    assert len(payload["nodes"]) == 4


def test_lineage_without_any_manifest_is_404_envelope(tmp_path, monkeypatch):
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "empty-store"))
    monkeypatch.setenv(PROJECT_DIR_ENV, str(tmp_path))

    status, payload = _get("/api/lineage", tmp_path / "no-runs")

    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_lineage_rejects_post(tmp_path):
    status, payload = route_request("POST", "/api/lineage", mount=tmp_path / "no-runs")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


# --- GET /api/runs/{run_id}/blast-radius --------------------------------------


def test_blast_radius_returns_modified_and_downstream(mount: Path):
    status, payload = _get(f"/api/runs/{RUN}/blast-radius", mount)

    assert status == 200
    assert payload == {
        "modified": ["model.proj.orders"],
        "downstream": ["model.proj.customers", "exposure.proj.dashboard"],
    }


def test_blast_radius_unknown_run_is_404_envelope(mount: Path):
    status, payload = _get("/api/runs/ghost__1/blast-radius", mount)
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_blast_radius_run_without_selection_is_404_envelope(tmp_path: Path):
    snapshot = tmp_path / "mount" / "runs" / "ship" / RUN
    snapshot.mkdir(parents=True)
    (snapshot / "manifest.json").write_text(json.dumps(MANIFEST))

    status, payload = _get(f"/api/runs/{RUN}/blast-radius", tmp_path / "mount")

    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_blast_radius_rejects_post(mount: Path):
    status, payload = route_request("POST", f"/api/runs/{RUN}/blast-radius", mount=mount)
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


@pytest.mark.parametrize(
    "run_id",
    ["..", "..%2F..%2Fetc", "%2e%2e%2f%2e%2e%2fartifacts"],
)
def test_blast_radius_run_id_cannot_traverse_the_mount(mount: Path, run_id: str):
    status, payload = _get(f"/api/runs/{run_id}/blast-radius", mount)
    assert status == 404
    assert payload["error"]["code"] == "not_found"


# --- s3-backed serving (add-object-store-snapshots D2/D6) --------------------


def _set_s3_root(monkeypatch) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")


def test_lineage_s3_snapshot_manifest_is_served(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)
    fake_s3.objects[f"root/runs/ship/{RUN}/manifest.json"] = (
        json.dumps(MANIFEST),
        datetime(2026, 6, 1, tzinfo=UTC),
    )

    status, payload = route_request("GET", "/api/lineage")

    assert status == 200
    assert set(payload) == {"nodes", "edges"}
    assert len(payload["nodes"]) == 4


def test_blast_radius_s3_selection_is_served(monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)
    stamp = datetime(2026, 6, 1, tzinfo=UTC)
    base = f"root/runs/ship/{RUN}"
    fake_s3.objects[f"{base}/selection.json"] = (json.dumps(SELECTION), stamp)
    fake_s3.objects[f"{base}/manifest.json"] = (json.dumps(MANIFEST), stamp)

    status, payload = route_request("GET", f"/api/runs/{RUN}/blast-radius")

    assert status == 200
    assert payload == {
        "modified": ["model.proj.orders"],
        "downstream": ["model.proj.customers", "exposure.proj.dashboard"],
    }


def test_blast_radius_s3_connectivity_is_store_unavailable(monkeypatch, fake_s3):
    from botocore.exceptions import EndpointConnectionError

    _set_s3_root(monkeypatch)
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")

    status, payload = route_request("GET", f"/api/runs/{RUN}/blast-radius")

    assert status == 503
    assert payload["error"]["code"] == "store_unavailable"