"""add-ci-runner-topology 5.1/5.3: artifact transport over the API (design D6/D7).

``GET``/``POST /api/artifacts/{project}/{env}/{name}`` against an injected
mount, plus the ``selection.json`` addition to the run-artifact allowlist.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from offtake.webapi import ArtifactPayload, route_request

# The fixture every docs/ui.md example mirrors.
MANIFEST = {
    "metadata": {"project_name": "proj"},
    "nodes": {"model.proj.orders": {"unique_id": "model.proj.orders"}},
}

ENVELOPE_KEYS = {"code", "message"}


@pytest.fixture()
def mount(tmp_path: Path) -> Path:
    return tmp_path / "mount"


def _request(method: str, path: str, mount: Path, body: bytes | None = None):
    return route_request(method, path, mount=mount, body=body)


def _assert_envelope(status: int, payload, expected: int, code: str) -> None:
    assert status == expected
    assert set(payload) == {"error"}
    assert set(payload["error"]) == ENVELOPE_KEYS
    assert payload["error"]["code"] == code


# --- 5.1: GET/POST /api/artifacts/{project}/{env}/{name} ---------------------


def test_post_then_get_round_trips_the_manifest(mount: Path) -> None:
    status, payload = _request(
        "POST", "/api/artifacts/proj/prod/manifest.json", mount, json.dumps(MANIFEST).encode()
    )
    assert status == 200
    assert payload == {"project": "proj", "env": "prod", "name": "manifest.json", "written": True}
    # persisted D7 layout: <mount>/<project>/<env>/<name>
    assert (mount / "proj" / "prod" / "manifest.json").is_file()

    status, payload = _request("GET", "/api/artifacts/proj/prod/manifest.json", mount)
    assert status == 200
    assert payload == MANIFEST
    assert isinstance(payload, ArtifactPayload)
    assert payload.filename == "manifest.json"  # served as a download


def test_foreign_manifest_is_rejected_with_nothing_written(mount: Path) -> None:
    foreign = {"metadata": {"project_name": "other"}, "nodes": {}}
    status, payload = _request(
        "POST", "/api/artifacts/proj/prod/manifest.json", mount, json.dumps(foreign).encode()
    )
    _assert_envelope(status, payload, 400, "invalid_request")
    assert not (mount / "proj").exists()


@pytest.mark.parametrize("name", ["manifest.json", "run_results.json", "catalog.json"])
def test_each_allowed_name_round_trips(mount: Path, name: str) -> None:
    document = MANIFEST if name == "manifest.json" else {"results": []}
    status, _ = _request("POST", f"/api/artifacts/proj/dev/{name}", mount, json.dumps(document).encode())
    assert status == 200
    status, payload = _request("GET", f"/api/artifacts/proj/dev/{name}", mount)
    assert status == 200
    assert payload == document


@pytest.mark.parametrize("name", ["selection.json", "notes.txt", "manifest.json.bak", ""])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_unknown_artifact_name_is_404_envelope(mount: Path, name: str, method: str) -> None:
    status, payload = _request(method, f"/api/artifacts/proj/prod/{name}", mount, b"{}")
    _assert_envelope(status, payload, 404, "not_found")


def test_get_absent_artifact_is_404_envelope(mount: Path) -> None:
    status, payload = _request("GET", "/api/artifacts/proj/prod/manifest.json", mount)
    _assert_envelope(status, payload, 404, "not_found")


@pytest.mark.parametrize("body", [None, b"", b"[1, 2]", b'"just a string"', b"null", b"{not json"])
def test_post_requires_a_json_object(mount: Path, body: bytes | None) -> None:
    status, payload = _request("POST", "/api/artifacts/proj/prod/run_results.json", mount, body)
    _assert_envelope(status, payload, 400, "invalid_request")
    assert not (mount / "proj").exists()


@pytest.mark.parametrize("path", [
    "/api/artifacts/../prod/manifest.json",
    "/api/artifacts/%2e%2e/prod/manifest.json",
    "/api/artifacts/a%2Fb/prod/manifest.json",
    "/api/artifacts/proj/%2e%2e/manifest.json",
])
def test_unsafe_project_or_env_segments_are_404_envelope(mount: Path, path: str) -> None:
    status, payload = _request("POST", path, mount, json.dumps(MANIFEST).encode())
    _assert_envelope(status, payload, 404, "not_found")
    assert not (mount / "proj").exists()


def test_artifact_routes_reject_put(mount: Path) -> None:
    status, payload = _request("PUT", "/api/artifacts/proj/prod/manifest.json", mount, b"{}")
    _assert_envelope(status, payload, 405, "method_not_allowed")


# --- 5.3: selection.json joins the run-artifact allowlist ---------------------


def _snapshot(mount: Path, run_id: str, *, with_selection: bool) -> dict:
    snapshot = mount / "runs" / "ship" / run_id
    snapshot.mkdir(parents=True)
    (snapshot / "manifest.json").write_text(json.dumps({"nodes": {}}), encoding="utf-8")
    selection = {"modified": ["model.proj.orders"], "downstream": ["model.proj.customers"]}
    if with_selection:
        (snapshot / "selection.json").write_text(json.dumps(selection), encoding="utf-8")
    return selection


def test_selection_download_for_a_snapshot_that_recorded_one(mount: Path) -> None:
    selection = _snapshot(mount, "ship__1", with_selection=True)
    status, payload = _request("GET", "/api/runs/ship__1/artifacts/selection.json", mount)
    assert status == 200
    assert payload == selection
    assert isinstance(payload, ArtifactPayload)
    assert payload.filename == "selection.json"


def test_selection_download_is_404_without_a_recorded_selection(mount: Path) -> None:
    _snapshot(mount, "ship__2", with_selection=False)
    status, payload = _request("GET", "/api/runs/ship__2/artifacts/selection.json", mount)
    _assert_envelope(status, payload, 404, "not_found")
