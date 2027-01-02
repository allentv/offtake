"""Add-login auth core: guard, session lifecycle, throttling (D1/D2/D3).

The shared conftest authenticates every request by default; this module
overrides that fixture so the real guard runs here.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.parse

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from offtake import artifacts, auth, documents, oidc
from offtake.webapi import CookiePayload, Json, RedirectPayload, route_request

# Stubbed OIDC provider (design D4): a real RS256 key pair so signature
# validation runs for real while every network call stays in-process.
ISSUER = "https://idp.example.test"
PROVIDER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ATTACKER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

CLIENT = "10.0.0.7"
PASSWORD = "correct-horse"


def verifier(username: str = "dev", password: str = PASSWORD, iterations: int = 1000) -> str:
    """One ``OFFTAKE_AUTH_USERS`` line for a known password (fast PBKDF2)."""
    salt = b"offtake-login-test"
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"{username}:pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def cookie_value(payload: Json) -> str:
    """Full Set-Cookie value of a cookie-carrying response (D5)."""
    assert isinstance(payload, (CookiePayload, RedirectPayload))
    assert payload.cookie is not None
    return payload.cookie


def cookie_of(payload: Json) -> str:
    """Request-side Cookie header (name=value only) from that value."""
    return cookie_value(payload).split(";", 1)[0]


def redirect_of(payload: Json) -> RedirectPayload:
    """Narrow a 302 response to its Location/cookie attributes."""
    assert isinstance(payload, RedirectPayload)
    return payload


def login(username: str = "dev", password: str = PASSWORD) -> tuple[int, Json]:
    body = json.dumps({"username": username, "password": password}).encode()
    return route_request("POST", "/api/auth/login", body=body, client=CLIENT)


@pytest.fixture(autouse=True)
def _authenticated_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path, _hermetic_artifacts_root: None
) -> None:
    """Override the shared conftest bypass: real guard, fresh store-backed
    auth state — one isolated store root per test (add-ha D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    oidc._DISCOVERY_CACHE.clear()
    oidc._JWKS_CACHE.clear()


def session_records() -> list[str]:
    """Session records currently in the store under this test's root."""
    return documents.list_keys(artifacts.artifacts_root(), auth.SESSIONS_KEY)


@pytest.fixture
def password_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier())


def test_protected_route_requires_session() -> None:
    status, payload = route_request("GET", "/api/jobs")
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"


def test_health_and_version_stay_public(monkeypatch: pytest.MonkeyPatch) -> None:
    assert route_request("GET", "/api/health") == (200, {"status": "ok"})
    assert route_request("GET", "/api/version") == (200, {"dbt_version": None})
    monkeypatch.setenv("OFFTAKE_DBT_VERSION", "1.9.2")
    assert route_request("GET", "/api/version") == (200, {"dbt_version": "1.9.2"})


def test_login_then_introspection_names_subject_and_method(password_account: None) -> None:
    status, payload = login()
    assert status == 200
    assert payload["subject"] == "dev"
    assert payload["method"] == "password"
    assert "HttpOnly" in cookie_value(payload)
    cookie = cookie_of(payload)
    assert route_request("GET", "/api/auth/session", cookie=cookie) == (
        200,
        {"subject": "dev", "method": "password", "roles": []},  # add-rbac D8: no role assigned
    )


def test_logout_revokes_session(password_account: None) -> None:
    _, payload = login()
    cookie = cookie_of(payload)
    status, cleared = route_request("POST", "/api/auth/logout", cookie=cookie)
    assert status == 200
    assert "Max-Age=0" in cookie_value(cleared)
    assert route_request("GET", "/api/auth/session", cookie=cookie)[0] == 401


def test_expired_session_is_unauthenticated(password_account: None) -> None:
    _, payload = login()
    cookie = cookie_of(payload)
    token = cookie.split("=", 1)[1]
    root = artifacts.artifacts_root()
    key = f"{auth.SESSIONS_KEY}/{token}.json"
    record = documents.get(root, key)
    assert record is not None
    documents.put(root, key, {**record, "expires": time.time() - 1})
    assert route_request("GET", "/api/auth/session", cookie=cookie)[0] == 401
    assert session_records() == []  # dropped with the lookup (pruned)


def test_repeated_failures_block_even_correct_credentials(password_account: None) -> None:
    for _ in range(auth.THROTTLE_LIMIT):
        status, _ = login(password="wrong")
        assert status == 401
    status, payload = login()  # correct password, already blocked
    assert status == 429
    assert payload["error"]["code"] == "throttled"


def test_wrong_password_error_is_generic(password_account: None) -> None:
    unknown = login(username="nobody")
    wrong = login(password="wrong-password")
    assert unknown[1] == wrong[1]  # no account enumeration
    assert unknown[1]["error"]["code"] == "invalid_credentials"


def test_login_rejects_missing_credentials() -> None:
    status, payload = route_request("POST", "/api/auth/login", body=b"{}")
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"


def test_verify_password_matches_only_configured_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier("alice", "secret-1"))
    assert auth.verify_password("alice", "secret-1")
    assert not auth.verify_password("alice", "wrong")
    assert not auth.verify_password("bob", "secret-1")


def test_accounts_configuration_holds_verifiers_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier("alice", "secret-1"))
    raw = os.environ[auth.AUTH_USERS_ENV]
    assert "secret-1" not in raw  # configuration carries one-way verifiers
    accounts = auth.load_accounts()
    assert set(accounts) == {"alice"}
    iterations, salt, digest = accounts["alice"]
    assert iterations >= 1
    assert b"secret-1" not in salt + digest


def test_malformed_verifier_lines_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        auth.AUTH_USERS_ENV,
        "\n".join(
            [
                "no-colon-line",
                "alice:bcrypt$2$deadbeef$cafe",
                "alice:pbkdf2_sha256$notanint$deadbeef$cafe",
                "alice:pbkdf2_sha256$1000$not-hex$cafe",
                verifier("bob", "keeping-this"),
            ]
        ),
    )
    accounts = auth.load_accounts()
    assert set(accounts) == {"bob"}  # malformed lines skipped, valid kept
    with pytest.raises(ValueError, match="expected <user>"):
        auth.parse_verifier_line("no-colon-line")


def test_accounts_load_from_file_and_env(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "users.txt"
    path.write_text(verifier("file-user", "pw-from-file") + "\n")
    monkeypatch.setenv(auth.USERS_FILE_ENV, str(path))
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier("env-user", "pw-from-env"))
    accounts = auth.load_accounts()
    assert set(accounts) == {"file-user", "env-user"}
    assert auth.verify_password("file-user", "pw-from-file")
    assert auth.verify_password("env-user", "pw-from-env")


# --- OIDC (design D4): stubbed provider, real signature validation -----


def oidc_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(oidc.ISSUER_ENV, ISSUER)
    monkeypatch.setenv(oidc.CLIENT_ID_ENV, "offtake-ui")


def stub_provider(monkeypatch: pytest.MonkeyPatch, id_token) -> None:
    """Discovery, JWKS and token endpoint in-process — no network."""

    def fake(url: str, data: bytes | None = None) -> dict:
        if url.endswith("openid-configuration"):
            return {
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "jwks_uri": f"{ISSUER}/jwks.json",
            }
        if url.endswith("jwks.json"):
            jwk = json.loads(RSAAlgorithm.to_jwk(PROVIDER_KEY.public_key()))
            jwk["kid"] = "test-key"
            return {"keys": [jwk]}
        if url.endswith("/token"):
            return {"id_token": id_token()}
        raise AssertionError(f"unexpected provider call: {url}")

    monkeypatch.setattr(oidc, "_http_json", fake)


def authorize_params(location: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)


def test_auth_methods_reports_configured_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    assert route_request("GET", "/api/auth/methods") == (200, {"password": False, "oidc": False})
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier())
    oidc_env(monkeypatch)
    assert route_request("GET", "/api/auth/methods") == (200, {"password": True, "oidc": True})


def test_oidc_round_trip_establishes_session(monkeypatch: pytest.MonkeyPatch) -> None:
    oidc_env(monkeypatch)
    captured: dict[str, str] = {}

    def id_token() -> str:
        claims = {
            "iss": ISSUER,
            "aud": "offtake-ui",
            "exp": int(time.time()) + 300,
            "sub": "provider-user-1",
            "nonce": captured["nonce"],
            "preferred_username": "alice@example.com",
        }
        return pyjwt.encode(claims, PROVIDER_KEY, algorithm="RS256", headers={"kid": "test-key"})

    stub_provider(monkeypatch, id_token)

    status, start = route_request("GET", "/api/auth/oidc/start?next=%2Fruns%2F42")
    assert status == 302
    params = authorize_params(redirect_of(start).location)
    captured["nonce"] = params["nonce"][0]
    assert params["code_challenge_method"] == ["S256"]
    assert params["redirect_uri"] == [oidc.DEFAULT_REDIRECT_URI]

    status, landing = route_request("GET", f"/api/auth/oidc/callback?code=authcode&state={params['state'][0]}")
    assert status == 302
    assert redirect_of(landing).location == "/runs/42"
    cookie = cookie_of(landing)
    assert route_request("GET", "/api/auth/session", cookie=cookie) == (
        200,
        {"subject": "alice@example.com", "method": "oidc", "roles": []},  # add-rbac D8
    )


def test_oidc_error_callback_lands_without_session(monkeypatch: pytest.MonkeyPatch) -> None:
    oidc_env(monkeypatch)
    status, landing = route_request("GET", "/api/auth/oidc/callback?error=access_denied&state=stolen")
    assert status == 302
    assert redirect_of(landing).location == "/login?error=signin_failed"
    assert redirect_of(landing).cookie is None
    assert session_records() == []
    assert route_request("GET", "/api/auth/session")[0] == 401


def test_oidc_rejected_signature_lands_without_session(monkeypatch: pytest.MonkeyPatch) -> None:
    oidc_env(monkeypatch)

    def forged_id_token() -> str:
        claims = {
            "iss": ISSUER,
            "aud": "offtake-ui",
            "exp": int(time.time()) + 300,
            "sub": "mallory",
            "nonce": "whatever",
        }
        return pyjwt.encode(claims, ATTACKER_KEY, algorithm="RS256", headers={"kid": "test-key"})

    stub_provider(monkeypatch, forged_id_token)
    _, start = route_request("GET", "/api/auth/oidc/start")
    params = authorize_params(redirect_of(start).location)
    status, landing = route_request("GET", f"/api/auth/oidc/callback?code=authcode&state={params['state'][0]}")
    assert status == 302
    assert redirect_of(landing).location == "/login?error=signin_failed"
    assert redirect_of(landing).cookie is None
    assert session_records() == []  # rejected before any session existed


def test_oidc_unsafe_next_falls_back_to_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    oidc_env(monkeypatch)

    def id_token() -> str:
        claims = {
            "iss": ISSUER,
            "aud": "offtake-ui",
            "exp": int(time.time()) + 300,
            "sub": "provider-user-1",
            "nonce": captured["nonce"],
        }
        return pyjwt.encode(claims, PROVIDER_KEY, algorithm="RS256", headers={"kid": "test-key"})

    stub_provider(monkeypatch, id_token)
    captured: dict[str, str] = {}
    _, start = route_request("GET", "/api/auth/oidc/start?next=https%3A%2F%2Fevil.example")
    params = authorize_params(redirect_of(start).location)
    captured["nonce"] = params["nonce"][0]
    _, landing = route_request("GET", f"/api/auth/oidc/callback?code=authcode&state={params['state'][0]}")
    assert redirect_of(landing).location == "/jobs"  # only same-origin paths survive
