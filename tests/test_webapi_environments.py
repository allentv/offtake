"""GET /api/environments — inventory, prod bootstrap status, context (D1-D3)."""

import pytest

from offtake import artifacts, profiles
from offtake.webapi import PROJECT_DIR_ENV, route_request


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch, tmp_path):
    """The endpoint reads project dir, store root, identity, and retries live."""
    for var in (artifacts.ARTIFACTS_ROOT_ENV, profiles.DEV_USER_ENV, "OFFTAKE_JOB_RETRIES"):
        monkeypatch.delenv(var, raising=False)
    # Nonexistent project dir: identity falls back to the directory name.
    monkeypatch.setenv(PROJECT_DIR_ENV, str(tmp_path / "project"))


def test_environments_payload_shape(monkeypatch, tmp_path):
    store = tmp_path / "store"
    (store / "project" / "prod").mkdir(parents=True)
    (store / "project" / "prod" / "manifest.json").write_text("{}")
    (store / "project" / "dev-allen").mkdir()
    (store / "project" / "dev-allen" / "manifest.json").write_text("{}")
    (store / "project" / "dev-allen" / "catalog.json").write_text("{}")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")
    monkeypatch.setenv("OFFTAKE_JOB_RETRIES", "3")

    status, payload = route_request("GET", "/api/environments")

    assert status == 200
    assert [env["key"] for env in payload["environments"]] == ["dev-allen", "prod"]
    dev = payload["environments"][0]
    assert (dev["has_manifest"], dev["has_catalog"]) == (True, True)
    assert dev["last_written"].endswith("+00:00")
    prod = next(env for env in payload["environments"] if env["key"] == "prod")
    assert payload["prod"] == {"seeded": True, "last_written": prod["last_written"]}
    assert payload["context"] == {
        "artifacts_root": str(store),
        "s3": False,
        "dev_environment": "dev-allen",
        "job_retries": 3,
    }


def test_environments_prod_without_manifest_is_unseeded(monkeypatch, tmp_path):
    store = tmp_path / "store"
    (store / "project" / "prod").mkdir(parents=True)
    (store / "project" / "prod" / "run_results.json").write_text("{}")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))

    status, payload = route_request("GET", "/api/environments")

    assert status == 200
    assert payload["prod"] == {"seeded": False, "last_written": None}


def test_environments_empty_store_reports_unset_context(monkeypatch, tmp_path):
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "absent"))

    status, payload = route_request("GET", "/api/environments")

    assert status == 200
    assert payload["environments"] == []
    assert payload["prod"] == {"seeded": False, "last_written": None}
    assert payload["context"] == {
        "artifacts_root": str(tmp_path / "absent"),
        "s3": False,
        "dev_environment": None,
        "job_retries": 1,
    }


def test_environments_s3_root_is_reflected_in_context(monkeypatch):
    class EmptyListing:
        def list_objects_v2(self, Bucket, Prefix, Delimiter=None):
            return {}

    monkeypatch.setattr(artifacts, "_s3_client", lambda: EmptyListing())
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")

    status, payload = route_request("GET", "/api/environments")

    assert status == 200
    assert payload["environments"] == []
    assert payload["context"]["s3"] is True
    assert payload["context"]["artifacts_root"] == "s3://store/root"


def test_environments_store_error_is_standard_envelope(monkeypatch, tmp_path):
    not_a_dir = tmp_path / "store"
    not_a_dir.write_text("")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(not_a_dir))

    status, payload = route_request("GET", "/api/environments")

    # add-object-store-snapshots D2: store failures are connectivity, not
    # internal errors — the store_unavailable envelope (5xx, same shape).
    assert status == 503
    assert payload["error"]["code"] == "store_unavailable"
    assert "not a directory" in payload["error"]["message"]


def test_environments_rejects_post():
    status, payload = route_request("POST", "/api/environments")

    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"