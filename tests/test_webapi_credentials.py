"""add-machine-credentials 4.1/4.2: credential admin API and its composed admin gate.

The shared conftest authenticates every request by default; this module
overrides that fixture (as tests/test_webapi_auth.py does) so the real
session-or-bearer guard runs here — the gate under test IS the composition
of the add-rbac guard with the new routes.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from offtake import artifacts, auth, credentials, rbac, webapi
from offtake.webapi import route_request

# Every route of task 4.1, all admin-gated and session-only.
ADMIN_ROUTES = (
    ("GET", "/api/credentials"),
    ("POST", "/api/credentials"),
    ("POST", "/api/credentials/abc/revoke"),
    ("POST", "/api/credentials/abc/rotate"),
)


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the shared conftest bypass: real guard, fresh store-backed
    auth state — one isolated store root per test (add-ha D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Empty role store per test — no bootstrap, no leftover assignments."""
    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.delenv(rbac.BOOTSTRAP_ADMINS_ENV, raising=False)
    rbac.load()
    rbac._SINKS.clear()


@pytest.fixture(autouse=True)
def _isolated_store_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every request below injects ``store=``; never build the process singleton."""
    monkeypatch.setattr(webapi.auth, "_credential_store_instance", None)


@pytest.fixture
def store(tmp_path) -> credentials.CredentialStore:
    return credentials.CredentialStore(tmp_path / "credentials.json")


@pytest.fixture
def admin_cookie() -> str:
    return as_role("root", "admin")


def session(subject: str) -> str:
    token = auth.create_session(subject, "password")
    return f"{auth.COOKIE_NAME}={token}"


def as_role(subject: str, role: str) -> str:
    rbac.set_role(subject, role)
    return session(subject)


def issue_body(**overrides) -> bytes:
    payload: dict = {"name": "ci", "scopes": ["artifacts:read"]}
    payload.update(overrides)
    return json.dumps(payload).encode()


def assert_error(status: int, payload, code: str) -> None:
    assert payload["error"]["code"] == code
    assert set(payload["error"]) == {"code", "message"}  # uniform envelope
    expected = {
        "unauthorized": 401,
        "invalid_credentials": 401,
        "forbidden": 403,
        "insufficient_scope": 403,
        "invalid_request": 400,
        "bad_request": 400,
        "not_found": 404,
        "method_not_allowed": 405,
    }
    assert status == expected[code]


# --- 4.2: the gate (guard composition, no gate code of our own) ---------------


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_unauthenticated_requests_are_401(method: str, path: str, store) -> None:
    status, payload = route_request(method, path, store=store, body=issue_body())
    assert_error(status, payload, "unauthorized")


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_non_admin_session_is_403_and_nothing_is_created(method: str, path: str, store) -> None:
    developer = as_role("sam", "developer")

    status, payload = route_request(method, path, cookie=developer, store=store, body=issue_body())

    assert_error(status, payload, "forbidden")
    assert store.list() == []  # denial happens before dispatch: no side effect


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_bearer_with_an_admin_subject_is_session_only(method: str, path: str, store) -> None:
    # D5: remote admins use the API with their session — the registry maps
    # all four routes session-only, so no credential scope ever admits them.
    rbac.set_role("bot", "admin")
    _, token = store.issue("admin-bot", ["artifacts:read", "ci:run"], subject="bot")
    headers = {"Authorization": f"Bearer {token}"}

    status, payload = route_request(method, path, store=store, headers=headers, body=issue_body())

    assert_error(status, payload, "insufficient_scope")
    assert store.list()[0]["name"] == "admin-bot"  # only the pre-existing entry


# --- 4.1: response shapes and the exactly-once token -------------------------


def test_admin_issue_list_revoke_rotate_contract(jobs_file, store) -> None:
    admin = as_role("root", "admin")
    rbac.set_role("ci", "viewer")  # the credential's subject, for presentation

    status, payload = route_request(
        "POST", "/api/credentials", cookie=admin, store=store, body=issue_body(scopes=["artifacts:read"])
    )
    assert status == 200
    assert set(payload) == {"credential", "token"}
    credential, token = payload["credential"], payload["token"]
    assert credential["name"] == "ci"
    assert credential["subject"] == "ci"  # D3: subject defaults to the name
    assert credential["scopes"] == ["artifacts:read"]
    assert credential["revoked_at"] is None
    assert token.startswith(f"otk_{credential['id']}_")

    # the token authenticates a protected route
    headers = {"Authorization": f"Bearer {token}"}
    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)
    assert status == 200

    # list: metadata only — no token value or hash anywhere in the body
    status, listing = route_request("GET", "/api/credentials", cookie=admin, store=store)
    assert status == 200
    assert set(listing) == {"credentials"}
    assert [entry["id"] for entry in listing["credentials"]] == [credential["id"]]
    dumped = json.dumps(listing)
    assert "token" not in dumped
    assert "token_hash" not in dumped
    assert token not in dumped

    # revoke: metadata reflects it and the old token 401s from the next request on
    status, payload = route_request(
        "POST", f"/api/credentials/{credential['id']}/revoke", cookie=admin, store=store
    )
    assert status == 200
    assert payload["credential"]["revoked_at"] is not None
    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)
    assert_error(status, payload, "unauthorized")

    # rotate: same id/name/scopes, new secret revealed once, old token dead
    status, payload = route_request(
        "POST", f"/api/credentials/{credential['id']}/rotate", cookie=admin, store=store
    )
    assert status == 200
    assert set(payload) == {"credential", "token"}
    assert payload["credential"]["id"] == credential["id"]
    assert payload["credential"]["name"] == "ci"
    assert payload["credential"]["scopes"] == ["artifacts:read"]
    assert payload["credential"]["revoked_at"] is None
    new_token = payload["token"]
    assert new_token != token

    status, _ = route_request(
        "GET", "/api/jobs", jobs_file=jobs_file, store=store, headers={"Authorization": f"Bearer {new_token}"}
    )
    assert status == 200
    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)
    assert_error(status, payload, "unauthorized")

    # still no token value after an issue+rotate sequence
    _, listing = route_request("GET", "/api/credentials", cookie=admin, store=store)
    dumped = json.dumps(listing)
    assert "token" not in dumped
    assert "token_hash" not in dumped
    assert token not in dumped
    assert new_token not in dumped


def test_issue_honors_an_explicit_subject(admin_cookie, store) -> None:
    status, payload = route_request(
        "POST", "/api/credentials", cookie=admin_cookie, store=store, body=issue_body(subject="ci-runner")
    )
    assert status == 200
    assert payload["credential"]["subject"] == "ci-runner"
    assert payload["credential"]["name"] == "ci"  # name and subject are independent


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"{not json", "invalid_request"),
        (b"{}", "bad_request"),  # missing name
        (issue_body(name=""), "bad_request"),  # empty name
        (json.dumps({"scopes": ["ci:run"]}).encode(), "bad_request"),  # missing scopes
        (issue_body(scopes="ci:run"), "bad_request"),  # not a list
        (issue_body(scopes=[1]), "bad_request"),  # not a list of strings
        (issue_body(scopes=["bogus:scope"]), "bad_request"),  # unknown scope
        (issue_body(subject=42), "bad_request"),  # invalid subject
        (issue_body(subject=""), "bad_request"),
    ],
)
def test_issue_rejects_bad_input_with_400_and_creates_nothing(admin_cookie, store, body, code) -> None:
    status, payload = route_request("POST", "/api/credentials", cookie=admin_cookie, store=store, body=body)

    assert_error(status, payload, code)
    assert store.list() == []


@pytest.mark.parametrize("action", ["revoke", "rotate"])
def test_unknown_credential_id_is_404(admin_cookie, store, action: str) -> None:
    status, payload = route_request(
        "POST", f"/api/credentials/ghost1234/{action}", cookie=admin_cookie, store=store
    )
    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert set(payload["error"]) == {"code", "message"}


def test_wrong_method_on_the_collection_is_405(admin_cookie, store) -> None:
    status, payload = route_request("DELETE", "/api/credentials", cookie=admin_cookie, store=store)
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


def test_unknown_credentials_subpath_is_404(admin_cookie, store) -> None:
    status, payload = route_request("POST", "/api/credentials/abc/expires", cookie=admin_cookie, store=store)
    assert status == 404
    assert payload["error"]["code"] == "not_found"


# --- machine-identity spec: the Airflow password stays out of the client trust path


def test_no_api_response_surfaces_the_airflow_password(monkeypatch, jobs_file, store) -> None:
    """Spec scenario 'Password is never surfaced': no envelope — success or
    error — may carry the server-side proxy password (design D7)."""
    sentinel = "s3cret-airflow-proxy"
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_PASSWORD", sentinel)

    responses = [
        # 200: public success carries no config values either
        route_request("GET", "/api/health"),
        # 401: unauthenticated envelope
        route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store),
        # 403: authenticated but under-privileged envelope
        route_request(
            "GET", "/api/credentials", jobs_file=jobs_file, cookie=as_role("nosy", "viewer"), store=store
        ),
    ]

    # 502: upstream failure — the error text must not leak credentials either
    def _boom(*args, **kwargs):  # urlopen passthrough
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    responses.append(
        route_request("GET", "/api/runs", jobs_file=jobs_file, cookie=as_role("reader", "viewer"), store=store)
    )

    assert [status for status, _ in responses] == [200, 401, 403, 502]  # envelope contract spot-check
    for status, payload in responses:
        assert sentinel not in json.dumps(payload), f"password leaked in {status} response: {payload!r}"
