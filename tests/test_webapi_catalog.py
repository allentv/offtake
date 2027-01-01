"""Catalog endpoint (add-catalog-support, design D3/D4).

Pure ``route_request`` tests over a temp artifact store — no sockets.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from botocore.exceptions import EndpointConnectionError

from offtake import artifacts
from offtake.webapi import PROJECT_DIR_ENV, route_request

# dbt catalog shape, served as-is (D4: no server-side projection).
CATALOG = {
    "nodes": {
        "model.proj.orders": {
            "id": "model.proj.orders",
            "metadata": {"type": "BASE TABLE", "schema": "main", "name": "orders"},
            "columns": {
                "order_id": {"type": "INTEGER", "index": 1, "name": "order_id", "comment": None},
            },
            "stats": {},
        },
    },
    "sources": {},
}


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> Path:
    """Isolated artifact-store root for a dbt project named ``proj``."""
    root = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "dbt_project.yml").write_text("name: proj\n")
    monkeypatch.setenv(PROJECT_DIR_ENV, str(project_dir))
    return root


def _write_catalog(root: Path, env: str, content: str, mtime: float) -> Path:
    env_dir = root / "proj" / env
    env_dir.mkdir(parents=True)
    path = env_dir / "catalog.json"
    path.write_text(content)
    os.utime(path, (mtime, mtime))
    return path


def _get(mount: Path | None = None):
    """mount=None resolves the store from ``$OFFTAKE_ARTIFACTS_ROOT`` (D2)."""
    return route_request("GET", "/api/catalog", mount=mount)


def _set_s3_root(monkeypatch) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")


# --- GET /api/catalog ---------------------------------------------------------


def test_catalog_prefers_prod_over_a_newer_dev_catalog(store: Path):
    # One root per D2: the injected mount IS the store root.
    _write_catalog(store, "dev-alice", json.dumps({"who": "alice"}), mtime=200.0)
    _write_catalog(store, "prod", json.dumps(CATALOG), mtime=100.0)

    status, payload = _get(store)

    assert status == 200
    assert payload == CATALOG  # prod's file, parsed as-is


def test_catalog_falls_back_to_the_newest_non_prod_catalog(store: Path):
    _write_catalog(store, "dev-alice", json.dumps({"who": "alice"}), mtime=100.0)
    _write_catalog(store, "dev-bob", json.dumps({"who": "bob"}), mtime=200.0)

    status, payload = _get(store)

    assert status == 200
    assert payload == {"who": "bob"}


def test_catalog_reads_env_dirs_from_the_mount(store: Path, tmp_path: Path):
    """The compose ui-api reaches env dirs through the artifacts bind mount."""
    _write_catalog(tmp_path / "mount", "prod", json.dumps(CATALOG), mtime=100.0)

    status, payload = _get(tmp_path / "mount")

    assert status == 200
    assert payload == CATALOG


def test_catalog_without_any_catalog_is_404_envelope(store: Path, tmp_path: Path):
    status, payload = _get(tmp_path / "mount")

    assert status == 404
    assert payload["error"]["code"] == "not_found"


@pytest.mark.parametrize("content", ["{definitely not json", "[1, 2, 3]"])
def test_catalog_unparseable_is_404_envelope(store: Path, content: str):
    _write_catalog(store, "prod", content, mtime=100.0)

    status, payload = _get(store)

    assert status == 404
    assert payload["error"]["code"] == "not_found"


# --- GET /api/catalog over an s3 store (add-object-store-snapshots D2/D6) ---


def test_catalog_s3_prefers_prod_over_a_newer_dev_catalog(
    store: Path, monkeypatch, fake_s3
):
    _set_s3_root(monkeypatch)
    fake_s3.objects["root/proj/dev-alice/catalog.json"] = (
        json.dumps({"who": "alice"}),
        datetime(2026, 6, 1, tzinfo=UTC),  # newer than prod
    )
    fake_s3.objects["root/proj/prod/catalog.json"] = (json.dumps(CATALOG), datetime(2026, 1, 1, tzinfo=UTC))

    status, payload = _get()

    assert status == 200
    assert payload == CATALOG


def test_catalog_s3_falls_back_to_the_newest_non_prod_catalog(
    store: Path, monkeypatch, fake_s3
):
    _set_s3_root(monkeypatch)
    fake_s3.objects["root/proj/dev-alice/catalog.json"] = (
        json.dumps({"who": "alice"}),
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    fake_s3.objects["root/proj/dev-bob/catalog.json"] = (
        json.dumps({"who": "bob"}),
        datetime(2026, 6, 1, tzinfo=UTC),
    )

    status, payload = _get()

    assert status == 200
    assert payload == {"who": "bob"}


def test_catalog_s3_bare_bucket_root_serves_without_a_key_prefix(
    store: Path, monkeypatch, fake_s3
):
    """A bare ``s3://store`` root (the documented compose/chart shape) has an
    empty prefix: the listing prefix must not gain a leading slash, or no
    key matches and a persisted catalog is never found."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store")
    fake_s3.objects["proj/dev/catalog.json"] = (
        json.dumps(CATALOG),
        datetime(2026, 6, 1, tzinfo=UTC),
    )

    status, payload = _get()

    assert status == 200
    assert payload == CATALOG


def test_catalog_s3_absent_is_404_envelope(store: Path, monkeypatch, fake_s3):
    _set_s3_root(monkeypatch)

    status, payload = _get()

    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_catalog_s3_connectivity_is_store_unavailable(
    store: Path, monkeypatch, fake_s3
):
    _set_s3_root(monkeypatch)
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")

    status, payload = _get()

    assert status == 503
    assert payload["error"]["code"] == "store_unavailable"


def test_catalog_rejects_post(tmp_path: Path):
    status, payload = route_request("POST", "/api/catalog", mount=tmp_path / "mount")

    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"
