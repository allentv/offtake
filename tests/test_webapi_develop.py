"""add-develop-preview tasks 3.1/3.2: the develop routes over in-process routing.

No socket: every request goes through the pure ``route_request`` facade into
the real FastAPI app — the real guard, the real body dependency, the real
envelope handlers. Execution is the stub dbt from test_develop_executor, so
success paths are full-flow and denial paths can prove nothing ever spawned.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import Request
from test_develop_executor import BASE, _stub

from offtake import artifacts, auth, develop, rbac
from offtake.webapi import develop_routes, route_request
from offtake.webapi.payloads import ApiError

COMPILE_OK_KEYS = {"ok", "select", "node", "environment", "compiled_sql", "duration_seconds"}
PREVIEW_OK_KEYS = {
    "ok", "select", "node", "environment", "rows", "row_count", "limit", "truncated", "duration_seconds",
}
ENVELOPE_KEYS = {"error"}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    develop.reset_bounds()
    project = tmp_path / "project"
    project.mkdir()
    scratch_root = tmp_path / "scratchroot"
    scratch_root.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))
    monkeypatch.setenv("OFFTAKE_DUCKDB_PATH", str(tmp_path / "warehouse" / "offtake.duckdb"))
    monkeypatch.setenv(develop.DEVELOP_ROOT_ENV, str(scratch_root))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "spawn_log.jsonl"))
    monkeypatch.setenv("STUB_ENV", str(tmp_path / "child_env.json"))
    monkeypatch.delenv("OFFTAKE_DEVELOP_SLOTS", raising=False)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))


def _spawned_commands(tmp_path: Path) -> list[str]:
    path = tmp_path / "spawn_log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["argv"][0] for line in path.read_text().splitlines()]


def _assert_envelope(status: int, payload, expected: int, code: str) -> None:
    assert status == expected, payload
    assert set(payload) == ENVELOPE_KEYS
    assert payload["error"]["code"] == code


def _post(target: str, body: bytes | None, **kwargs):
    return route_request("POST", target, body=body, **kwargs)


# --- success paths (full flow through the real app) --------------------------


def test_compile_success_payload(tmp_path: Path) -> None:
    status, payload = _post("/api/develop/compile", b'{"select": "m1"}')
    assert status == 200
    assert set(payload) == COMPILE_OK_KEYS
    assert payload["ok"] is True
    assert payload["select"] == "m1"
    assert payload["node"] == "m1"
    assert payload["environment"] == "dev-test"  # the conftest principal's workspace
    assert payload["compiled_sql"] == "select 1 as id"
    assert isinstance(payload["duration_seconds"], float)


def test_preview_success_payload_with_default_limit(tmp_path: Path) -> None:
    status, payload = _post("/api/develop/preview", b'{"select": "m1"}')
    assert status == 200
    assert set(payload) == PREVIEW_OK_KEYS
    assert payload["rows"] == [{"id": 1, "label": "row-one"}]
    assert payload["row_count"] == 1
    assert payload["limit"] == 100
    assert payload["truncated"] is False


def test_freshness_success_is_results_only(tmp_path: Path) -> None:
    status, payload = _post("/api/develop/freshness", b"{}")
    assert status == 200
    assert set(payload) == {"ok", "results", "duration_seconds"}
    assert payload["results"] == [
        {"source": "raw", "status": "pass"},
        {"source": "raw", "status": "warn"},
    ]


def test_dbt_failure_is_data_not_the_envelope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "show":
    sys.stderr.write("[error] [Generic (dbt1000)]: Catalog Error: relation does not exist\\n")
    sys.exit(1)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, body))
    status, payload = _post("/api/develop/preview", b'{"select": "m1"}')
    assert status == 200  # dbt's own failure: ok:false, never a 4xx/5xx
    assert payload["ok"] is False
    assert payload["errors"] == [
        {"node": "m1", "message": "[Generic (dbt1000)]: Catalog Error: relation does not exist"}
    ]


# --- method gate and scope ---------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_non_post_is_the_405_envelope(method: str) -> None:
    status, payload = route_request(method, "/api/develop/preview", body=b"{}")
    _assert_envelope(status, payload, 405, "method_not_allowed")


def test_no_other_develop_endpoint_exists(tmp_path: Path) -> None:
    # the scope amendment: only compile/preview/freshness execute — build is 404
    status, payload = _post("/api/develop/build", b'{"select": "m1"}')
    _assert_envelope(status, payload, 404, "not_found")
    assert _spawned_commands(tmp_path) == []  # not even a parse


def test_unknown_node_is_404_and_only_parse_ran(tmp_path: Path) -> None:
    status, payload = _post("/api/develop/compile", b'{"select": "ghost"}')
    _assert_envelope(status, payload, 404, "not_found")
    assert _spawned_commands(tmp_path) == ["parse"]
    assert list((tmp_path / "scratchroot").iterdir()) == []


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b'{"select": "select * from events"}', "invalid_selector"),
        (b'{"select": "tag:daily+"}', "invalid_selector"),
        (b'{"select": "m1", "identity": "mallory"}', "invalid_request"),
        (b'{"select": "m1", "limit": 0}', "invalid_limit"),
        (b"not json", "invalid_request"),
        (None, "invalid_request"),
    ],
)
def test_validation_reaches_the_envelope_with_no_execution(body: bytes | None, code: str, tmp_path: Path) -> None:
    status, payload = _post("/api/develop/preview", body)
    _assert_envelope(status, payload, 400, code)
    assert _spawned_commands(tmp_path) == []


# --- body-cap dependency (413 before / instead of buffering) -----------------


def test_declared_content_length_over_the_cap_is_413_before_reading(tmp_path: Path) -> None:
    # a small body that DECLARED a huge length still 413s: the header check
    # runs before any buffering.
    status, payload = _post("/api/develop/preview", b'{"select": "m1"}', headers={"content-length": "70000"})
    _assert_envelope(status, payload, 413, "request_too_large")
    assert _spawned_commands(tmp_path) == []


def test_actual_body_over_the_cap_is_413_despite_a_small_length(tmp_path: Path) -> None:
    base = b'{"select": "my_model"}'
    body = base[:-1] + b" " * (develop.MAX_BODY_BYTES + 1 - len(base)) + b"}"
    status, payload = _post("/api/develop/preview", body, headers={"content-length": "10"})
    _assert_envelope(status, payload, 413, "request_too_large")
    assert _spawned_commands(tmp_path) == []


def test_body_without_a_length_header_is_still_capped(tmp_path: Path) -> None:
    base = b'{"select": "my_model"}'
    body = base[:-1] + b" " * (develop.MAX_BODY_BYTES + 1 - len(base)) + b"}"
    status, payload = _post("/api/develop/compile", body)
    _assert_envelope(status, payload, 413, "request_too_large")
    assert _spawned_commands(tmp_path) == []


def _request_with_cached_body(cached: bytes) -> Request:
    scope = {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}

    async def receive():
        raise AssertionError("a cached body must be reused, never re-read")

    request = Request(scope, receive)
    request._body = cached  # the guard's device-auth cache (seams.raw_body semantics)
    return request


def test_guard_cached_body_over_the_cap_is_rejected() -> None:
    with pytest.raises(ApiError) as excinfo:
        asyncio.run(develop_routes.develop_body(_request_with_cached_body(b"x" * (develop.MAX_BODY_BYTES + 1))))
    assert (excinfo.value.status, excinfo.value.code) == (413, "request_too_large")


def test_guard_cached_body_under_the_cap_is_reused() -> None:
    assert asyncio.run(develop_routes.develop_body(_request_with_cached_body(b'{"select": "m1"}'))) == b'{"select": "m1"}'


# --- authentication and fresh role resolution -------------------------------


def test_unauthenticated_compile_is_401_without_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(auth, "session_from_cookie", lambda cookie: None)
    status, payload = _post("/api/develop/compile", b'{"select": "m1"}')
    _assert_envelope(status, payload, 401, "unauthorized")
    assert _spawned_commands(tmp_path) == []


def test_viewer_is_403_without_execution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        auth, "session_from_cookie", lambda cookie: {"subject": "sam", "method": "password"}
    )
    rbac.set_role("sam", "viewer")
    status, payload = _post("/api/develop/preview", b'{"select": "m1"}')
    _assert_envelope(status, payload, 403, "forbidden")
    assert _spawned_commands(tmp_path) == []


def test_role_change_applies_on_the_next_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        auth, "session_from_cookie", lambda cookie: {"subject": "sam", "method": "password"}
    )
    rbac.set_role("sam", "developer")
    assert _post("/api/develop/compile", b'{"select": "m1"}')[0] == 200

    rbac.set_role("sam", "viewer")  # admin demotes; same credential, no re-login
    status, payload = _post("/api/develop/compile", b'{"select": "m1"}')
    _assert_envelope(status, payload, 403, "forbidden")

    rbac.set_role("sam", "developer")  # promotion
    assert _post("/api/develop/compile", b'{"select": "m1"}')[0] == 200
    assert _spawned_commands(tmp_path) == ["parse", "compile", "parse", "compile"]
