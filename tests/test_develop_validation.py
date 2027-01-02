"""add-develop-preview task 1.1: request validation — every rejection path.

Each rejection must raise the pinned envelope BEFORE any execution: the
spawn spy below records every attempted dbt child, and a rejected request
leaves it empty. The pass-through cases (boundary sizes, valid limits)
prove the cap/validation boundaries are where they say they are.
"""

from __future__ import annotations

import json

import pytest

from offtake import artifacts, develop
from offtake.webapi.payloads import ApiError

ACTIONS = ("compile", "preview", "freshness")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Hermetic env for the pass-through cases + fresh serialization primitives."""
    develop.reset_bounds()
    monkeypatch.delenv(develop.DEVELOP_ROOT_ENV, raising=False)
    monkeypatch.setenv("OFFTAKE_DUCKDB_PATH", str(tmp_path / "warehouse" / "offtake.duckdb"))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))


@pytest.fixture()
def spawns(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Spy on the only execution seam; validation must never reach it."""
    calls: list[list[str]] = []

    def fake(argv: list[str], *, cwd, env, deadline, action) -> tuple[int, str, str]:
        calls.append(argv)
        return 0, "", ""

    monkeypatch.setattr(develop, "_spawn", fake)
    return calls


def _reject(action: str, body: bytes | None, status: int, code: str) -> None:
    with pytest.raises(ApiError) as excinfo:
        develop.handle(action, body, "tester")
    assert (excinfo.value.status, excinfo.value.code) == (status, code)


# --- body cap -> JSON object -> fields (the contract's check order) ----------


@pytest.mark.parametrize("action", ACTIONS)
def test_absent_or_empty_body_is_invalid_request(action: str, spawns: list) -> None:
    for body in (None, b""):
        _reject(action, body, 400, "invalid_request")
    assert spawns == []


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"a string"', b"42"])
def test_non_object_json_is_invalid_request(body: bytes, spawns: list) -> None:
    _reject("preview", body, 400, "invalid_request")
    assert spawns == []


def test_body_cap_is_checked_before_json_parsing(spawns: list) -> None:
    # Not JSON at all — the cap still wins, exactly as the contract orders it.
    _reject("compile", b"x" * (develop.MAX_BODY_BYTES + 1), 413, "request_too_large")
    assert spawns == []


def test_body_exactly_at_the_cap_passes_validation(spawns: list) -> None:
    pad = develop.MAX_BODY_BYTES - len(b'{"select": "my_model"}')
    body = b'{"select": "my_model"' + b" " * pad + b"}"
    assert len(body) == develop.MAX_BODY_BYTES
    # Valid at the cap: execution is reached (parse runs, empty manifest -> 404).
    _reject("compile", body, 404, "not_found")
    assert len(spawns) == 1


def test_body_one_byte_over_the_cap_is_rejected(spawns: list) -> None:
    base = b'{"select": "my_model"}'
    body = base[:-1] + b" " * (develop.MAX_BODY_BYTES + 1 - len(base)) + b"}"
    assert len(body) == develop.MAX_BODY_BYTES + 1
    _reject("compile", body, 413, "request_too_large")
    assert spawns == []


@pytest.mark.parametrize("field", ["identity", "target", "environment", "credential", "extra"])
def test_undocumented_fields_are_invalid_request(field: str, spawns: list) -> None:
    body = json.dumps({"select": "my_model", field: "anything"}).encode()
    _reject("compile", body, 400, "invalid_request")
    assert spawns == []


def test_limit_is_only_documented_for_preview(spawns: list) -> None:
    body = b'{"select": "my_model", "limit": 10}'
    _reject("compile", body, 400, "invalid_request")
    _reject("freshness", body, 400, "invalid_request")
    assert spawns == []


# --- selector shape ----------------------------------------------------------


@pytest.mark.parametrize("action", ("compile", "preview"))
def test_missing_select_is_invalid_request(action: str, spawns: list) -> None:
    _reject(action, b"{}", 400, "invalid_request")
    assert spawns == []


@pytest.mark.parametrize("value", [123, None, ["my_model"], {"name": "my_model"}, 1.5])
def test_non_string_select_is_invalid_selector(value, spawns: list) -> None:
    body = json.dumps({"select": value}).encode()
    _reject("preview", body, 400, "invalid_selector")
    assert spawns == []


@pytest.mark.parametrize(
    "value",
    [
        "",  # empty
        "a" * 257,  # over the 256-char bound
        "select * from events",  # SQL text
        "tag:daily+",  # selection expression
        "state:modified+",
        "+my_model",
        "my model",  # whitespace
        "1model",  # leading digit
        "model\n",  # trailing control character (the $-quirk trap)
        "m; rm -rf /",  # command text
        "$(whoami)",
    ],
)
def test_malformed_selectors_are_invalid_selector(value: str, spawns: list) -> None:
    body = json.dumps({"select": value}).encode()
    _reject("preview", body, 400, "invalid_selector")
    assert spawns == []


@pytest.mark.parametrize("value", ["my_model", "my-model.v2_x", "a" * 256, "MODEL_1"])
def test_well_formed_selectors_pass_shape_validation(value: str, spawns: list) -> None:
    body = json.dumps({"select": value}).encode()
    _reject("compile", body, 404, "not_found")  # empty stub manifest: resolved, then missing
    assert len(spawns) == 1  # parse ran; the shape check let it through


def test_selector_is_checked_before_limit(spawns: list) -> None:
    body = b'{"select": "bad select", "limit": 0}'
    _reject("preview", body, 400, "invalid_selector")
    assert spawns == []


# --- limit coercion ----------------------------------------------------------


@pytest.mark.parametrize("value", [0, -1, 1001, 1_000_000, 1.5, "10", True, False, [10], {"n": 1}])
def test_invalid_limits_are_invalid_limit(value, spawns: list) -> None:
    body = json.dumps({"select": "my_model", "limit": value}).encode()
    _reject("preview", body, 400, "invalid_limit")
    assert spawns == []


def test_integral_float_limits_coerce_to_int() -> None:
    assert develop.validate("preview", b'{"select": "m", "limit": 25.0}') == ("m", 25)


def test_limit_defaults_to_100() -> None:
    assert develop.validate("preview", b'{"select": "m"}') == ("m", 100)
    assert develop.validate("preview", b'{"select": "m", "limit": null}') == ("m", 100)
    assert develop.validate("preview", b'{"select": "m", "limit": 1000}') == ("m", 1000)


def test_freshness_body_without_select_is_valid() -> None:
    assert develop.validate("freshness", b"{}") == (None, 100)
    assert develop.validate("freshness", b'{"select": "raw_events"}') == ("raw_events", 100)
