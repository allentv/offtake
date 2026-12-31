"""add-ci-runner-topology 2.1-2.5: the CI run API on ui-api (design D1/D2/D3).

Handler tests over ``route_request`` with an injected mount: body threading
(2.1), create validation with no-run-on-failure (2.2), status polling through
worker updates (2.3), topology freshness (2.4), and the pinned
permission/scope mapping (2.5).
"""

from __future__ import annotations

import base64
import io
import json
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from offtake import credentials, webapi
from offtake.webapi import route_request

RUN_ID = "ci_0123456789abcdef01234567"
ENVELOPE_KEYS = {"code", "message"}


def _source_bytes() -> bytes:
    """A tiny project archive gzipped the way the CLI packs source."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo(name="dbt_project.yml")
        payload = b"name: proj\n"
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _create_body(**overrides) -> dict:
    body = {
        "v": 1,
        "pr": 42,
        "command": "run",
        "select": "tag:ci",
        "full_refresh": False,
        "skip_lint": True,
        "source": {"data": base64.b64encode(_source_bytes()).decode()},
    }
    body.update(overrides)
    return body


def _encode(body: dict) -> bytes:
    return json.dumps(body).encode()


def _post(body: bytes | None, mount: Path):
    return route_request("POST", "/api/ci/runs", mount=mount, body=body)


def _get(path: str, mount: Path):
    return route_request("GET", path, mount=mount)


def _assert_envelope(status: int, payload, expected: int, code: str) -> None:
    assert status == expected
    assert set(payload) == {"error"}
    assert set(payload["error"]) == ENVELOPE_KEYS
    assert payload["error"]["code"] == code


@pytest.fixture()
def mount(tmp_path: Path) -> Path:
    return tmp_path / "mount"


# --- 2.1: body threads through the router ------------------------------------


def test_router_threads_body_to_post_routes_and_none_to_get(mount: Path) -> None:
    status, payload = route_request("GET", "/api/health", mount=mount, body=None)
    assert (status, payload) == (200, {"status": "ok"})

    status, payload = _post(_encode(_create_body()), mount)
    assert status == 201
    assert payload["status"] == "queued"


# --- 2.2: POST /api/ci/runs --------------------------------------------------


def test_create_stages_run_and_responds_201(mount: Path) -> None:
    status, payload = _post(_encode(_create_body()), mount)
    assert status == 201
    assert payload == {"v": 1, "run_id": payload["run_id"], "pr": 42, "schema": "offtake_ci_42", "status": "queued"}
    run_id = payload["run_id"]
    assert run_id.startswith("ci_")
    assert len(run_id) == 3 + 24
    assert all(char in "0123456789abcdef" for char in run_id[3:])

    run_dir = mount / "runs" / "ci" / run_id
    assert (run_dir / "source.tar.gz").read_bytes() == _source_bytes()
    record = json.loads((run_dir / "run.json").read_text())
    assert record == {
        "v": 1,
        "run_id": run_id,
        "pr": 42,
        "command": "run",
        "select": "tag:ci",
        "full_refresh": False,
        "skip_lint": True,
        "schema": "offtake_ci_42",
        "status": "queued",
        "exit_code": None,
        "queued_at": record["queued_at"],
        "started_at": None,
        "finished_at": None,
    }
    queued_at = datetime.fromisoformat(record["queued_at"])
    assert queued_at.tzinfo is not None  # ISO-8601 UTC


def test_create_ignores_unknown_fields_per_vendor_invisibility(mount: Path) -> None:
    status, payload = _post(_encode(_create_body(ci_vendor="jenkins", x=True)), mount)
    assert status == 201
    assert payload["pr"] == 42


@pytest.mark.parametrize(
    ("body", "code"),
    [
        pytest.param(_encode(_create_body(v=2)), "invalid_request", id="unsupported-version"),
        pytest.param(_encode({"pr": 42, "command": "run", "source": _create_body()["source"]}), "invalid_request",
                     id="missing-version"),
        pytest.param(_encode(_create_body(pr=0)), "invalid_request", id="pr-zero"),
        pytest.param(_encode(_create_body(pr=-3)), "invalid_request", id="pr-negative"),
        pytest.param(_encode(_create_body(pr="42")), "invalid_request", id="pr-string"),
        pytest.param(_encode(_create_body(pr=True)), "invalid_request", id="pr-bool"),
        pytest.param(_encode({key: value for key, value in _create_body().items() if key != "pr"}), "invalid_request",
                     id="pr-missing"),
        pytest.param(_encode(_create_body(command="apply")), "invalid_request", id="command-outside-enum"),
        pytest.param(_encode({key: value for key, value in _create_body().items() if key != "command"}),
                     "invalid_request", id="command-missing"),
        pytest.param(_encode(_create_body(select="")), "invalid_request", id="empty-select"),
        pytest.param(_encode(_create_body(select=7)), "invalid_request", id="non-string-select"),
        pytest.param(_encode(_create_body(full_refresh="yes")), "invalid_request", id="non-bool-full-refresh"),
        pytest.param(_encode(_create_body(skip_lint=1)), "invalid_request", id="non-bool-skip-lint"),
        pytest.param(_encode({key: value for key, value in _create_body().items() if key != "source"}),
                     "invalid_request", id="source-missing"),
        pytest.param(_encode(_create_body(source={})), "invalid_request", id="source-data-missing"),
        pytest.param(_encode(_create_body(source={"data": "not base64!!"})), "invalid_request", id="bad-base64"),
        pytest.param(_encode(_create_body(source={"data": base64.b64encode(b"plain, not gzip").decode()})),
                     "invalid_request", id="not-gzip"),
        pytest.param(
            _encode(_create_body(source={"data": _create_body()["source"]["data"], "sha256": "0" * 64})),
            "invalid_request",
            id="sha256-mismatch",
        ),
        pytest.param(b"[1, 2]", "invalid_request", id="non-object-json"),
        pytest.param(b"this is not json", "invalid_request", id="malformed-json"),
    ],
)
def test_create_invalid_payload_is_envelope_and_no_run_directory(body: bytes, code: str, mount: Path) -> None:
    status, payload = _post(body, mount)
    _assert_envelope(status, payload, 400, code)
    assert not (mount / "runs").exists()  # validation never reaches the filesystem


def test_create_oversize_source_is_413_envelope(monkeypatch: pytest.MonkeyPatch, mount: Path) -> None:
    monkeypatch.setattr(webapi.ci, "CI_SOURCE_MAX_BYTES", 16)
    status, payload = _post(_encode(_create_body()), mount)
    _assert_envelope(status, payload, 413, "payload_too_large")
    assert not (mount / "runs").exists()


def test_create_rejects_wrong_method(mount: Path) -> None:
    status, payload = _get("/api/ci/runs", mount)
    _assert_envelope(status, payload, 405, "method_not_allowed")


# --- 2.3: GET /api/ci/runs/{run_id} ------------------------------------------


def test_status_serves_the_freshly_created_run(mount: Path) -> None:
    _, created = _post(_encode(_create_body()), mount)
    status, payload = _get(f"/api/ci/runs/{created['run_id']}", mount)
    assert status == 200
    assert set(payload) == {
        "v", "run_id", "status", "exit_code", "pr", "schema", "queued_at", "started_at", "finished_at",
    }
    assert payload["v"] == 1
    assert payload["run_id"] == created["run_id"]
    assert payload["status"] == "queued"
    assert payload["exit_code"] is None
    assert payload["pr"] == 42
    assert payload["schema"] == "offtake_ci_42"
    assert payload["queued_at"] is not None
    assert payload["started_at"] is None
    assert payload["finished_at"] is None


def _seed_worker_record(mount: Path, run_id: str, **fields) -> dict:
    """A run.json exactly as the worker's atomic replacement writes it (D1)."""
    record = {
        "v": 1,
        "run_id": run_id,
        "pr": 42,
        "command": "run",
        "select": "tag:ci",
        "full_refresh": False,
        "skip_lint": True,
        "schema": "offtake_ci_42",
        "status": "queued",
        "exit_code": None,
        "queued_at": "2026-12-31T10:00:00+00:00",
        "started_at": None,
        "finished_at": None,
    }
    record.update(fields)
    run_dir = mount / "runs" / "ci" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    return record


@pytest.mark.parametrize(
    ("state", "exit_code", "started_at", "finished_at"),
    [
        pytest.param("queued", None, None, None, id="queued"),
        pytest.param("running", None, "2026-12-31T10:00:05+00:00", None, id="running"),
        pytest.param("passed", 0, "2026-12-31T10:00:05+00:00", "2026-12-31T10:03:00+00:00", id="passed"),
        pytest.param("failed", 1, "2026-12-31T10:00:05+00:00", "2026-12-31T10:03:00+00:00", id="failed"),
        pytest.param("error", 2, "2026-12-31T10:00:05+00:00", "2026-12-31T10:00:30+00:00", id="error"),
    ],
)
def test_status_reports_each_state(mount: Path, state: str, exit_code, started_at, finished_at) -> None:
    _seed_worker_record(mount, RUN_ID, status=state, exit_code=exit_code, started_at=started_at,
                        finished_at=finished_at)
    status, payload = _get(f"/api/ci/runs/{RUN_ID}", mount)
    assert status == 200
    assert payload["status"] == state
    assert payload["exit_code"] == exit_code
    assert payload["queued_at"] == "2026-12-31T10:00:00+00:00"
    assert payload["started_at"] == started_at
    assert payload["finished_at"] == finished_at


def test_status_follows_a_worker_replacement_of_a_created_run(mount: Path) -> None:
    _, created = _post(_encode(_create_body()), mount)
    run_id = created["run_id"]
    run_dir = mount / "runs" / "ci" / run_id
    record = json.loads((run_dir / "run.json").read_text())
    record.update(
        {"status": "failed", "exit_code": 1, "started_at": "2026-12-31T11:00:00+00:00",
         "finished_at": "2026-12-31T11:02:00+00:00"}
    )
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")

    status, payload = _get(f"/api/ci/runs/{run_id}", mount)
    assert status == 200
    assert payload["status"] == "failed"
    assert payload["exit_code"] == 1
    assert payload["finished_at"] == "2026-12-31T11:02:00+00:00"


@pytest.mark.parametrize("run_id", ["ci_ghost", ".", "..", "a%2Fb", "a%5Cb", "%2e%2e", "ci_%00x"])
def test_status_unknown_or_traversing_ids_are_404_envelope(mount: Path, run_id: str) -> None:
    status, payload = _get(f"/api/ci/runs/{run_id}", mount)
    _assert_envelope(status, payload, 404, "not_found")


@pytest.mark.parametrize("content", ["not json", json.dumps({"status": "bogus"}), json.dumps(["queued"])])
def test_status_unreadable_run_record_is_404_envelope(mount: Path, content: str) -> None:
    run_dir = mount / "runs" / "ci" / RUN_ID
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(content, encoding="utf-8")
    status, payload = _get(f"/api/ci/runs/{RUN_ID}", mount)
    _assert_envelope(status, payload, 404, "not_found")


# --- 2.4: GET /api/ci/topology -----------------------------------------------


def _write_worker(mount: Path, heartbeat_at: str | None, warehouse_reachable: bool = True) -> None:
    record: dict = {"worker_id": "runner-1", "warehouse_reachable": warehouse_reachable}
    if heartbeat_at is not None:
        record["heartbeat_at"] = heartbeat_at
    (mount / "_ci").mkdir(parents=True, exist_ok=True)
    (mount / "_ci" / "worker.json").write_text(json.dumps(record), encoding="utf-8")


def test_topology_reports_a_fresh_worker(mount: Path) -> None:
    heartbeat = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    _write_worker(mount, heartbeat)
    status, payload = _get("/api/ci/topology", mount)
    assert (status, payload) == (
        200,
        {"runner_available": True, "warehouse_reachable": True, "heartbeat_at": heartbeat},
    )


def test_topology_reports_a_stale_worker_as_unavailable(mount: Path) -> None:
    heartbeat = (datetime.now(UTC) - timedelta(seconds=webapi.CI_HEARTBEAT_FRESH_S + 1)).isoformat()
    _write_worker(mount, heartbeat, warehouse_reachable=True)
    status, payload = _get("/api/ci/topology", mount)
    assert status == 200
    assert payload == {
        "runner_available": False,  # older than 3 x the 10 s interval
        "warehouse_reachable": True,  # last probe still reported as-is
        "heartbeat_at": heartbeat,
    }


def test_topology_without_a_worker_file_is_not_ready(mount: Path) -> None:
    status, payload = _get("/api/ci/topology", mount)
    assert (status, payload) == (
        200,
        {"runner_available": False, "warehouse_reachable": False, "heartbeat_at": None},
    )


def test_topology_with_an_unparseable_heartbeat_is_not_ready(mount: Path) -> None:
    _write_worker(mount, "not-a-timestamp")
    status, payload = _get("/api/ci/topology", mount)
    assert status == 200
    assert payload["runner_available"] is False
    assert payload["heartbeat_at"] == "not-a-timestamp"


def test_topology_rejects_wrong_method(mount: Path) -> None:
    status, payload = route_request("POST", "/api/ci/topology", mount=mount, body=b"{}")
    _assert_envelope(status, payload, 405, "method_not_allowed")


# --- 2.5: pinned guard + scope mapping ---------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "permission", "scopes"),
    [
        pytest.param("POST", "/api/ci/runs", "run-dev", {"ci:run", "agent:write"}, id="ci-create"),
        pytest.param("GET", f"/api/ci/runs/{RUN_ID}", "read", {"artifacts:read", "agent:read"}, id="ci-status"),
        pytest.param("GET", "/api/ci/topology", "read", {"artifacts:read", "agent:read"}, id="ci-topology"),
        pytest.param("GET", "/api/artifacts/proj/prod/manifest.json", "read", {"artifacts:read", "agent:read"},
                     id="artifact-get"),
        pytest.param("POST", "/api/artifacts/proj/prod/manifest.json", "run-dev", {"artifacts:write"},
                     id="artifact-post"),
    ],
)
def test_routes_pin_their_permission_and_bearer_scopes(
    method: str, path: str, permission: str, scopes: set[str]
) -> None:
    assert webapi.declared_permission(method, path) == permission
    assert credentials.acceptable_scopes(method, path) == frozenset(scopes)
