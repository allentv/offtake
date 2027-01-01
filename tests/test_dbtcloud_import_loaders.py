"""Loader tests for the dbt Cloud importer: file input, API fetch, parity (task 3.1)."""

import email.message
import json
import urllib.error
import urllib.request

import pytest

from offtake.dbtcloud_import import (
    DbtCloudImportError,
    dump_document,
    fetch_jobs,
    load_jobs_file,
    map_jobs,
)

VALID_EXPORT = {
    "jobs": [
        {
            "name": "nightly",
            "id": 1,
            "triggers": {"schedule": True},
            "schedule": {"cron": "0 3 * * *"},
            "settings": {"target_name": "dev"},
            "execute_steps": ["dbt build --select tag:daily"],
        }
    ]
}


def write_export(tmp_path, payload: object) -> str:
    path = tmp_path / "export.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload))
    return str(path)


# --- file loader shape validation -------------------------------------------


def test_load_valid_export(tmp_path):
    path = write_export(tmp_path, VALID_EXPORT)
    assert load_jobs_file(path) == VALID_EXPORT["jobs"]


def test_load_not_json(tmp_path):
    path = write_export(tmp_path, "{not json")
    with pytest.raises(DbtCloudImportError, match="not valid JSON"):
        load_jobs_file(path)


def test_load_non_object_payload(tmp_path):
    path = write_export(tmp_path, [1, 2])
    with pytest.raises(DbtCloudImportError, match="expected a JSON object"):
        load_jobs_file(path)


def test_load_missing_jobs_key(tmp_path):
    path = write_export(tmp_path, {"data": []})
    with pytest.raises(DbtCloudImportError, match="missing a 'jobs' array"):
        load_jobs_file(path)


def test_load_jobs_not_a_list(tmp_path):
    path = write_export(tmp_path, {"jobs": {"name": "x"}})
    with pytest.raises(DbtCloudImportError, match="'jobs' must be an array"):
        load_jobs_file(path)


def test_load_empty_jobs(tmp_path):
    path = write_export(tmp_path, {"jobs": []})
    with pytest.raises(DbtCloudImportError, match="empty"):
        load_jobs_file(path)


def test_load_non_object_job(tmp_path):
    path = write_export(tmp_path, {"jobs": [{"name": "a"}, "nope"]})
    with pytest.raises(DbtCloudImportError, match=r"jobs\[1\] must be an object"):
        load_jobs_file(path)


def test_load_duplicate_names(tmp_path):
    path = write_export(tmp_path, {"jobs": [{"name": "a"}, {"name": "a"}]})
    with pytest.raises(DbtCloudImportError, match="duplicate job name 'a'"):
        load_jobs_file(path)


def test_load_missing_name(tmp_path):
    path = write_export(tmp_path, {"jobs": [{"state": 1}]})
    with pytest.raises(DbtCloudImportError, match="non-empty 'name'"):
        load_jobs_file(path)


def test_load_unreadable_path(tmp_path):
    with pytest.raises(DbtCloudImportError, match="cannot read"):
        load_jobs_file(str(tmp_path / "absent.json"))


# --- fetch loader (urlopen monkeypatched; never hits the network) -----------


class _FakeResponse:
    def __init__(self, payload: object):
        self.body = json.dumps(payload).encode()
        self.closed = False

    def read(self) -> bytes:
        return self.body

    def close(self) -> None:
        self.closed = True


def test_fetch_success_jobs_envelope(monkeypatch):
    seen: dict = {}

    def fake_urlopen(request, timeout=None):
        seen["request"] = request
        seen["timeout"] = timeout
        return _FakeResponse({"jobs": [{"name": "nightly"}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    jobs = fetch_jobs("sekrit-token", "123")
    assert jobs == [{"name": "nightly"}]
    request = seen["request"]
    assert request.full_url == "https://cloud.getdbt.com/api/v4/projects/123/jobs/"
    assert request.get_header("Authorization") == "Bearer sekrit-token"
    assert seen["timeout"] is not None


def test_fetch_accepts_v4_data_envelope(monkeypatch):
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse({"data": [{"name": "n"}], "status": {"code": 200}}),
    )
    assert fetch_jobs("t", "9") == [{"name": "n"}]


def test_fetch_custom_base_url(monkeypatch):
    seen: dict = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        return _FakeResponse({"jobs": [{"name": "n"}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    fetch_jobs("t", "9", base_url="https://dbt.example.com/")
    assert seen["url"] == "https://dbt.example.com/api/v4/projects/9/jobs/"


def test_fetch_http_401_raises_without_leaking_token(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", email.message.Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(DbtCloudImportError) as exc:
        fetch_jobs("super-secret-token", "123")
    message = str(exc.value)
    assert "HTTP 401" in message
    assert "super-secret-token" not in message
    assert "cloud.getdbt.com" not in message


def test_fetch_network_error_raises(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(DbtCloudImportError, match="request failed"):
        fetch_jobs("t", "123")


def test_fetch_bad_shape_raises(monkeypatch):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=None: _FakeResponse({"status": {"code": 200}})
    )
    with pytest.raises(DbtCloudImportError, match="missing a 'jobs' array"):
        fetch_jobs("t", "123")


def test_fetch_invalid_json_raises(monkeypatch):
    class _RawResponse(_FakeResponse):
        def __init__(self):
            self.body = b"<html>gateway error</html>"
            self.closed = False

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout=None: _RawResponse())
    with pytest.raises(DbtCloudImportError, match="invalid JSON"):
        fetch_jobs("t", "123")


def test_fetch_empty_jobs_raises(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout=None: _FakeResponse({"jobs": []}))
    with pytest.raises(DbtCloudImportError, match="empty"):
        fetch_jobs("t", "123")


def test_file_and_fetch_paths_produce_identical_output(tmp_path, monkeypatch):
    """Same job data through both loaders -> byte-identical document + warnings."""
    path = write_export(tmp_path, VALID_EXPORT)
    from_file = load_jobs_file(path)

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=None: _FakeResponse(VALID_EXPORT)
    )
    from_fetch = fetch_jobs("t", "1")

    doc_a, warn_a = map_jobs(from_file, "proj")
    doc_b, warn_b = map_jobs(from_fetch, "proj")
    assert dump_document(doc_a) == dump_document(doc_b)
    assert warn_a == warn_b
