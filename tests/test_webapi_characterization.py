"""Characterization matrix for the stdlib -> FastAPI port (adopt-fastapi-stack D3).

GOLDEN REPLAY: every row below was captured against the ORIGINAL
``ThreadingHTTPServer`` implementation before the port. This file must pass
UNCHANGED after the FastAPI cutover -- a row that needs editing is a
client-visible behavior change that requires a spec amendment first, never a
test update.

Failure classes pinned (task 2.1): 401 / 403 / 404 / 405 / 400 body-validation
and admin bad-request / 409 conflict / 429 throttled / 503 store_unavailable,
plus the envelope-shape invariant on EVERY failure row: the body is exactly
``{"error": {"code", "message"}}`` and never carries FastAPI's
``{"detail": ...}`` default shape.

Guard-order + spec-scenario coverage (task 2.2), scenario -> row:

  login/spec.md
    API without a session            -> guarded-read-401, admin-route-401
    Expired session                  -> expired-session-401
    Session introspection            -> session-introspection-401
    Wrong password                   -> login-wrong-password-401
    Repeated failures are blocked    -> login-throttled-429 (dedicated test)
    Version pin reachable w/o session-> health-public, version-public

  authorization/spec.md
    Unauthenticated stays 401        -> guarded-read-401 (never 403)
    Non-admin cannot manage roles    -> non-admin-roles-403
    Undeclared route requires admin  -> undeclared-route-403
    Approval endpoints demand admin  -> non-admin-credentials-403
    Invalid role name rejected       -> roles-bad-request-400
    Last admin cannot be removed     -> roles-conflict-409

  machine-identity/spec.md
    Non-admin issuance is denied     -> non-admin-credentials-403
    Invalid token (no session fallback) -> bearer-no-fallback-401
    Unmapped route admits no bearer  -> unmapped-bearer-403
    Exchange not configured          -> workload-exchange-401

  dev-proxy/spec.md
    Forged / unsigned / revoked grant-> device-no-fallback-401 (401, and a
      valid session cookie present proves no cookie fallback)
    Malformed request-target         -> malformed-target-401 (fail-closed)

Scenarios without an HTTP failure envelope (OIDC pages, doctor exit codes,
socket permissions, throttle counting internals) live in their own test files;
this matrix owns the (route, failure-mode) -> (status, envelope) grid only.
"""

from __future__ import annotations

import json

import pytest
from botocore.exceptions import EndpointConnectionError

from offtake import artifacts, auth, credentials, deviceauth, grants
from offtake.webapi import route_request

CLIENT = "10.0.0.9"


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the shared conftest auth bypass: the REAL guard runs here,
    with fully hermetic auth/device/version state (same override pattern as
    tests/test_webapi_auth.py — the fixture name must shadow conftest's)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))  # store-backed auth state
    # Unknown accounts always fail like wrong ones, whatever the shell exports.
    monkeypatch.setattr(auth, "load_accounts", dict)
    monkeypatch.delenv("OFFTAKE_DBT_VERSION", raising=False)
    monkeypatch.setenv(grants.DEVICES_FILE_ENV, str(tmp_path / "devices.json"))
    grants.reset()


@pytest.fixture()
def store(tmp_path) -> credentials.CredentialStore:
    return credentials.CredentialStore(tmp_path / "credentials.json")


def session(subject: str) -> str:
    token = auth.create_session(subject, "password")
    return f"{auth.COOKIE_NAME}={token}"


def bearer_headers(store: credentials.CredentialStore) -> dict[str, str]:
    _, token = store.issue("cred-matrix", ["artifacts:read"], subject="bot")
    return {"Authorization": f"Bearer {token}"}


def assert_failure(status: int, payload, expected_status: int, expected_code: str) -> None:
    """The uniform envelope, exactly -- the invariant the port must not break."""
    assert status == expected_status, f"status {status} != {expected_status}: {payload!r}"
    assert set(payload) == {"error"}, f"non-envelope error body: {payload!r}"
    assert set(payload["error"]) == {"code", "message"}, f"envelope keys drifted: {payload!r}"
    assert payload["error"]["code"] == expected_code
    assert isinstance(payload["error"]["message"], str)


# --- the grid: (method, target, kwargs, status, code-or-None, exact payload) ---

CASES = [
    # success rows (exempt/public paths still run through the real guard)
    pytest.param("GET", "/api/health", {}, 200, None, {"status": "ok"}, id="health-public"),
    pytest.param("GET", "/api/version", {}, 200, None, {"dbt_version": None}, id="version-public"),
    # 401 guard rows (no credentials at all)
    pytest.param("GET", "/api/jobs", {}, 401, "unauthorized", None, id="guarded-read-401"),
    pytest.param("GET", "/api/roles", {}, 401, "unauthorized", None, id="admin-route-401"),
    pytest.param(
        "GET",
        "/api/jobs",
        {"cookie": f"{auth.COOKIE_NAME}=expired-token"},
        401,
        "unauthorized",
        None,
        id="expired-session-401",
    ),
    pytest.param("GET", "/api/auth/session", {}, 401, "unauthorized", None, id="session-introspection-401"),
    # login envelope rows (auth namespace: guard-exempt, handler-owned)
    pytest.param(
        "POST",
        "/api/auth/login",
        {"body": json.dumps({"username": "dev", "password": "wrong"}).encode(), "client": CLIENT},
        401,
        "invalid_credentials",
        None,
        id="login-wrong-password-401",
    ),
    pytest.param(
        "POST",
        "/api/auth/login",
        {"body": b"{not json", "client": CLIENT},
        400,
        "invalid_request",
        None,
        id="login-bad-json-400",
    ),
    pytest.param(
        "POST",
        "/api/auth/login",
        {"body": b"{}", "client": CLIENT},
        400,
        "invalid_request",
        None,
        id="login-missing-fields-400",
    ),
    # 403 rows (authenticated, insufficient permission)
    pytest.param(
        "GET",
        "/api/roles",
        {"session": "ghost"},
        403,
        "forbidden",
        None,
        id="non-admin-roles-403",
    ),
    pytest.param(
        "GET",
        "/api/undeclared-route",
        {"session": "ghost"},
        403,
        "forbidden",
        None,
        id="undeclared-route-403",
    ),
    pytest.param(
        "POST",
        "/api/credentials",
        {"session": "ghost", "body": b'{"name": "x", "scopes": ["artifacts:read"]}'},
        403,
        "forbidden",
        None,
        id="non-admin-credentials-403",
    ),
    pytest.param(
        "GET",
        "/api/no-such-route",
        {"headers": "bearer"},
        403,
        "insufficient_scope",
        None,
        id="unmapped-bearer-403",
    ),
    # 404 / 405 (admin session, routing layer)
    pytest.param(
        "GET",
        "/api/no-such-route",
        {"session": "test"},
        404,
        "not_found",
        None,
        id="unknown-route-404",
    ),
    pytest.param(
        "POST",
        "/api/jobs",
        {"session": "test"},
        405,
        "method_not_allowed",
        None,
        id="wrong-method-405",
    ),
    # admin family envelopes (authorization spec)
    pytest.param(
        "PUT",
        "/api/roles/sam",
        {"session": "test", "body": json.dumps({"role": "superuser"}).encode()},
        400,
        "bad_request",
        None,
        id="roles-bad-request-400",
    ),
    pytest.param(
        "PUT",
        "/api/roles/test",
        {"session": "test", "body": json.dumps({"role": "viewer"}).encode()},
        409,
        "conflict",
        None,
        id="roles-conflict-409",
    ),
    # machine-identity exchange envelope (auth namespace, handler-owned)
    pytest.param(
        "POST",
        "/api/auth/workload-token",
        {"body": json.dumps({"token": "not-a-jwt"}).encode(), "client": CLIENT},
        401,
        "unauthorized",
        None,
        id="workload-exchange-401",
    ),
    # guard order: a present bearer/device NEVER falls back to the session
    pytest.param(
        "GET",
        "/api/jobs",
        {"session": "test", "headers": {"Authorization": "Bearer garbage"}},
        401,
        "unauthorized",
        None,
        id="bearer-no-fallback-401",
    ),
    pytest.param(
        "GET",
        "/api/jobs",
        {
            "session": "test",
            "headers": {
                deviceauth.DEVICE_ID_HEADER: "unknown-device",
                deviceauth.DEVICE_AUTH_HEADER: "not-a-signature",
            },
        },
        401,
        "unauthorized",
        None,
        id="device-no-fallback-401",
    ),
    # malformed request-target still reaches the guard (fail-closed, no crash)
    pytest.param(
        "GET",
        "http://[::1/x",
        {},
        401,
        "unauthorized",
        None,
        id="malformed-target-401",
    ),
]


@pytest.mark.parametrize(("method", "target", "kwargs", "status", "code", "exact"), CASES)
def test_characterization_matrix(
    method, target, kwargs, status, code, exact, jobs_file, store
) -> None:
    extra: dict = {}
    if "session" in kwargs:
        extra["cookie"] = session(kwargs["session"])
    elif "cookie" in kwargs:
        extra["cookie"] = kwargs["cookie"]
    if "headers" in kwargs:
        extra["headers"] = (
            bearer_headers(store) if kwargs["headers"] == "bearer" else kwargs["headers"]
        )
    if "body" in kwargs:
        extra["body"] = kwargs["body"]
    if "client" in kwargs:
        extra["client"] = kwargs["client"]

    got_status, payload = route_request(
        method, target, jobs_file=jobs_file, store=store, **extra
    )

    if exact is not None:
        assert got_status == status
        assert payload == exact
    else:
        assert_failure(got_status, payload, status, code)


def test_login_throttled_429(jobs_file, store, monkeypatch) -> None:
    """login/spec: repeated failures are blocked -- 429 throttled envelope."""
    monkeypatch.setattr(auth, "throttle_retry_after", lambda _client, _username: 1.0)
    status, payload = route_request(
        "POST",
        "/api/auth/login",
        jobs_file=jobs_file,
        store=store,
        body=json.dumps({"username": "dev", "password": "correct"}).encode(),
        client=CLIENT,
    )
    assert_failure(status, payload, 429, "throttled")


def test_catalog_store_unavailable_503(jobs_file, store, monkeypatch, fake_s3) -> None:
    """object-store spec: connectivity failure is the 503 envelope."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    # Sessions are store records now (add-ha D2): mint while the store
    # answers, then take the store down — the outage still maps to the envelope.
    cookie = session("test")
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")
    status, payload = route_request("GET", "/api/catalog", jobs_file=jobs_file, store=store, cookie=cookie)
    assert_failure(status, payload, 503, "store_unavailable")
