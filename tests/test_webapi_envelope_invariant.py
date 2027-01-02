"""Envelope invariant for the FastAPI port (adopt-fastapi-stack D3, task 3.1).

No error body may ever carry FastAPI's ``{"detail": ...}`` default shape:
every failure — framework, guard, or domain — answers exactly
``{"error": {"code", "message"}}``. The rows below exercise the paths that
exist from the first cutover task on (guard 401/403 and the 404 fallback);
the characterization matrix pins the full grid once every router lands.
"""

from __future__ import annotations

from typing import Any

import pytest

from offtake import artifacts, auth
from offtake.webapi import route_request


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the shared conftest auth bypass: the REAL guard runs here,
    with store-backed auth state under an isolated per-test root."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.delenv("OFFTAKE_DBT_VERSION", raising=False)


def session(subject: str) -> str:
    token = auth.create_session(subject, "password")
    return f"{auth.COOKIE_NAME}={token}"


@pytest.mark.parametrize(
    ("method", "target", "kwargs", "expected_status", "expected_code"),
    [
        pytest.param("GET", "/api/jobs", {}, 401, "unauthorized", id="guard-401"),
        pytest.param("GET", "/api/no-such-route", {}, 401, "unauthorized", id="guard-401-unknown-path"),
        pytest.param(
            "GET",
            "/api/undeclared-route",
            {"session": "ghost"},
            403,
            "forbidden",
            id="guard-403-undeclared",
        ),
        pytest.param(
            "GET",
            "/api/no-such-route",
            {"session": "test"},
            404,
            "not_found",
            id="dispatch-404",
        ),
        pytest.param(
            "POST",
            "/api/health",
            {"session": "test"},
            405,
            "method_not_allowed",
            id="method-405",
        ),
    ],
)
def test_error_bodies_are_exactly_the_envelope(
    method, target, kwargs, expected_status, expected_code
) -> None:
    # Cookies build at call time: the autouse fixture clears auth state
    # after collection, so a param-time session() token would be stale.
    call: dict[str, Any] = {"cookie": session(kwargs["session"])} if "session" in kwargs else {}
    status, payload = route_request(method, target, **call)

    assert status == expected_status, f"{status} != {expected_status}: {payload!r}"
    assert set(payload) == {"error"}, f"non-envelope error body: {payload!r}"
    assert set(payload["error"]) == {"code", "message"}, f"envelope keys drifted: {payload!r}"
    assert payload["error"]["code"] == expected_code
    assert isinstance(payload["error"]["message"], str)
    assert "detail" not in payload, f"FastAPI default shape leaked: {payload!r}"
