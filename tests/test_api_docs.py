"""Route-table ⇔ OpenAPI document parity + the api-docs spec scenarios
(adopt-fastapi-stack tasks 4.1/4.2).

The document is generated from the same route definitions serving traffic,
so the parity tests pin both directions: every live route appears in the
served ``/api/openapi.json`` with a success response schema (or the
documented 302 redirect), and the document carries no phantom path or
method. The scenario tests then walk ``specs/api-docs/spec.md``: validation
consistency, the rendered page, the proxy namespace, no secrets, and the
public/protected split.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from offtake import alerts, artifacts, auth, oidc
from offtake.webapi import get_app, iter_routes, route_request

OPERATIONS = {"get", "post", "put", "delete", "patch", "head", "options"}
SUCCESS_METHODS = {"get", "post", "put", "delete", "patch"}


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the conftest auth bypass: the access scenarios need the real
    guard; auth state is store records, so each test gets its own root."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.delenv("OFFTAKE_DBT_VERSION", raising=False)


def _document() -> dict:
    status, payload = route_request("GET", "/api/openapi.json")
    assert status == 200, payload
    return payload


def _live_routes() -> set[tuple[str, str]]:
    live: set[tuple[str, str]] = set()
    for route in iter_routes(get_app()):
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if not isinstance(path, str) or not path.startswith("/"):
            continue
        for method in methods or set():
            lowered = method.lower()
            if lowered in OPERATIONS:
                live.add((lowered, path))
    return live


def test_every_live_route_is_documented_with_a_success_schema() -> None:
    document = _document()
    for method, path in sorted(_live_routes()):
        if method not in SUCCESS_METHODS:
            continue
        assert path in document["paths"], f"undocumented path: {path}"
        operation = document["paths"][path].get(method)
        assert operation is not None, f"undocumented operation: {method.upper()} {path}"
        responses = operation["responses"]
        has_success_schema = any(
            code.startswith("2") and "content" in body for code, body in responses.items()
        )
        assert has_success_schema or "302" in responses, (
            f"{method.upper()} {path} has no success response schema: {sorted(responses)}"
        )


def test_document_has_no_phantom_paths_or_methods() -> None:
    document = _document()
    live = _live_routes()
    for path, operations in document["paths"].items():
        for method in operations:
            assert (method, path) in live, f"document lists a route that does not exist: {method.upper()} {path}"


def test_error_envelopes_are_documented_on_every_operation() -> None:
    """The uniform failure envelope is part of the published contract (D4)."""
    document = _document()
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            if method not in SUCCESS_METHODS:
                continue
            responses = operation["responses"]
            for code in ("401", "403", "404"):
                assert code in responses, f"{method.upper()} {path} does not document {code}"


def test_core_read_endpoints_are_listed() -> None:
    """api-docs scenario 1: the document lists the core read endpoints."""
    document = _document()
    for path in ("/api/jobs", "/api/runs", "/api/catalog"):
        assert path in document["paths"], path
        assert "get" in document["paths"][path]


# --- api-docs spec scenarios -------------------------------------------------


def test_document_matches_live_validation() -> None:
    """api-docs scenario: an omitted required field is rejected as documented."""
    document = _document()
    login = document["paths"]["/api/auth/login"]["post"]
    schema = login["requestBody"]["content"]["application/json"]["schema"]
    required = schema.get("required", [])
    assert "username" in required and "password" in required

    status, payload = route_request("POST", "/api/auth/login", body=b"{}")

    assert status == 400, payload
    assert payload["error"]["code"] == "invalid_request"


def test_docs_page_renders_locally() -> None:
    """api-docs scenario: the page renders the document interactively, no CDN."""
    status, payload = route_request("GET", "/api/docs")

    assert status == 200, payload
    html = payload["html"]
    assert "<html" in html
    assert 'fetch("/api/openapi.json")' in html  # renders the live document
    assert "<script" in html and "try it" in html.lower()  # interactive
    assert "https://" not in html, "page must not fetch anything off-site"
    assert 'src="http' not in html, "no external script/style assets"


def test_docs_paths_ride_the_existing_proxy_rule() -> None:
    """api-docs scenario: the routes live under /api/, forwarded unchanged."""
    caddy = Path("config/caddy/Caddyfile").read_text(encoding="utf-8")
    assert "@api path /api /api/*" in caddy, "proxy must keep forwarding /api/* to ui-api"
    for path in ("/api/docs", "/api/openapi.json"):
        assert path.startswith("/api/"), path


def test_document_contains_no_configured_secret() -> None:
    """api-docs scenario: the published contract carries structure only."""
    secrets = {
        alerts.SLACK_WEBHOOK_ENV: "https://hooks.slack.example/SECRETHOOK",
        auth.AUTH_USERS_ENV: "alice:pbkdf2_sha256$SECRETSECRET",
        oidc.CLIENT_SECRET_ENV: "oidc-client-SECRETVALUE",
        alerts.SMTP_HOST_ENV: "smtp.secret.example",
    }
    with pytest.MonkeyPatch.context() as patch:
        for name, value in secrets.items():
            patch.setenv(name, value)
        status, payload = route_request("GET", "/api/openapi.json")

    assert status == 200
    document = json.dumps(payload)
    for value in secrets.values():
        assert value not in document, f"secret leaked into the document: {value}"


def test_document_is_readable_without_a_session() -> None:
    """api-docs scenario: anonymous read of the contract."""
    status, payload = route_request("GET", "/api/openapi.json")
    assert status == 200, payload

    status, payload = route_request("GET", "/api/docs")
    assert status == 200, payload


def test_protected_routes_stay_protected() -> None:
    """api-docs scenario: the docs surface changes nothing behind it."""
    status, payload = route_request("GET", "/api/environments")

    assert status == 401, payload
    assert set(payload) == {"error"}
    assert payload["error"]["code"] == "unauthorized"
