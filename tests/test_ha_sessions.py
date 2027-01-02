"""Store-backed auth state across processes (add-ha-control-plane tasks 2.1–2.3).

One filesystem store root (``shared_root``), two interpreters
(``run_in_process``): a session, an attempt counter, or an OIDC state
created in one control-plane process is honored — or refused — by the
other. The module fixture shadows conftest's auth bypass so the real
guard runs here against the shared store (the login spec's
cross-process scenarios: session honored by any process, logout applies
to every process, attempt limit counts across processes, callback served
by another process).
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from two_process import run_in_process

from offtake import auth, documents, oidc
from offtake.webapi import CookiePayload, Json, RedirectPayload, route_request

ISSUER = "https://idp.example.test"
CLIENT = "203.0.113.9"
PASSWORD = "correct-horse"


@pytest.fixture(autouse=True)
def _authenticated_by_default(shared_root: Path) -> None:
    """Shadow conftest's stub so the real guard runs; every record this
    process writes lives under the shared root children inherit."""
    oidc._DISCOVERY_CACHE.clear()
    oidc._JWKS_CACHE.clear()


@pytest.fixture
def password_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier())


def verifier(username: str = "dev", password: str = PASSWORD, iterations: int = 1000) -> str:
    """One ``OFFTAKE_AUTH_USERS`` line for a known password (fast PBKDF2)."""
    salt = b"offtake-login-test"
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"{username}:pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def login(username: str = "dev", password: str = PASSWORD) -> tuple[int, Json]:
    body = json.dumps({"username": username, "password": password}).encode()
    return route_request("POST", "/api/auth/login", body=body, client=CLIENT)


def cookie_of(payload: Json) -> str:
    """Request-side Cookie header (name=value only) from a set-cookie payload."""
    assert isinstance(payload, (CookiePayload, RedirectPayload))
    assert payload.cookie is not None
    return payload.cookie.split(";", 1)[0]


def redirect_of(payload: Json) -> RedirectPayload:
    assert isinstance(payload, RedirectPayload)
    return payload


# --- child-process scripts (one JSON line on stdout) ------------------------


def _session_probe(cookie: str) -> str:
    """Process B: one authenticated request against the shared store."""
    return (
        "import json\n"
        "from offtake.webapi import route_request\n"
        f"status, payload = route_request('GET', '/api/auth/session', cookie={cookie!r})\n"
        "print(json.dumps({'status': status, 'payload': payload}))"
    )


def _throttle_probe(failed: int, final_password: str) -> str:
    """Process B: ``failed`` wrong sign-ins, then one attempt with
    ``final_password``; answers are status codes or error codes."""
    passwords = ["wrong"] * failed + [final_password]
    return (
        "import json\n"
        "from offtake.webapi import route_request\n"
        f"passwords = {passwords!r}\n"
        "answers = []\n"
        "for password in passwords:\n"
        "    body = json.dumps({'username': 'dev', 'password': password}).encode()\n"
        f"    status, payload = route_request('POST', '/api/auth/login', body=body, client={CLIENT!r})\n"
        "    answers.append(status if status == 200 else payload['error']['code'])\n"
        "print(json.dumps(answers))"
    )


def _oidc_callback_script(state: str, nonce: str, repeats: int = 1) -> str:
    """Process B: stubbed provider (its own key) plus the callback,
    ``repeats`` times — a second pass proves single use from within."""
    return (
        "import json, time\n"
        "import jwt as pyjwt\n"
        "from cryptography.hazmat.primitives.asymmetric import rsa\n"
        "from jwt.algorithms import RSAAlgorithm\n"
        "from offtake import oidc\n"
        f"ISSUER = {ISSUER!r}\n"
        "KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"
        "def fake(url, data=None):\n"
        "    if url.endswith('openid-configuration'):\n"
        "        return {'issuer': ISSUER, 'authorization_endpoint': ISSUER + '/authorize',\n"
        "                'token_endpoint': ISSUER + '/token', 'jwks_uri': ISSUER + '/jwks.json'}\n"
        "    if url.endswith('jwks.json'):\n"
        "        jwk = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))\n"
        "        jwk['kid'] = 'test-key'\n"
        "        return {'keys': [jwk]}\n"
        "    if url.endswith('/token'):\n"
        "        claims = {'iss': ISSUER, 'aud': 'offtake-ui', 'exp': int(time.time()) + 300,\n"
        "                  'sub': 'provider-user-1', 'nonce': NONCE,\n"
        "                  'preferred_username': 'alice@example.com'}\n"
        "        return {'id_token': pyjwt.encode(claims, KEY, algorithm='RS256', headers={'kid': 'test-key'})}\n"
        "    raise AssertionError('unexpected provider call: ' + url)\n"
        "oidc._http_json = fake\n"
        f"NONCE = {nonce!r}\n"
        f"state = {state!r}\n"
        "results = []\n"
        f"for _ in range({repeats}):\n"
        "    redirect, token = oidc.callback({'state': [state], 'code': ['authcode']})\n"
        "    results.append({'redirect': redirect, 'token': token})\n"
        "print(json.dumps(results))"
    )


# --- OIDC fixtures for process A -------------------------------------------


def _oidc_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(oidc.ISSUER_ENV, ISSUER)
    monkeypatch.setenv(oidc.CLIENT_ID_ENV, "offtake-ui")


def _stub_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discovery only: process A starts authorizations, never exchanges."""

    def fake(url: str, data: bytes | None = None) -> dict:
        assert url.endswith("openid-configuration"), url
        return {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/jwks.json",
        }

    monkeypatch.setattr(oidc, "_http_json", fake)


def _start_authorize(next_url: str = "%2Fjobs") -> tuple[str, str]:
    """Authorize through this process: the (state, nonce) pair the provider
    would deliver back to whichever process serves the callback."""
    status, landing = route_request("GET", f"/api/auth/oidc/start?next={next_url}")
    assert status == 302
    params = parse_qs(urlsplit(redirect_of(landing).location).query)
    return params["state"][0], params["nonce"][0]


def _expire_state(root: Path | str, state: str) -> None:
    """Push a pending state past ``AUTH_REQUEST_TTL`` (expiry is data)."""
    key = f"{oidc.AUTH_REQUESTS_KEY}/{state}.json"
    record = documents.get(root, key)
    assert record is not None
    documents.put(root, key, {**record, "created": time.time() - oidc.AUTH_REQUEST_TTL - 1})


# --- 2.1: sessions -----------------------------------------------------------


def test_session_is_honored_and_revoked_across_processes(shared_root, password_account) -> None:
    status, payload = login()
    assert status == 200
    cookie = cookie_of(payload)

    # Process B honors the session minted here.
    assert run_in_process(_session_probe(cookie)) == {
        "status": 200,
        "payload": {"subject": "dev", "method": "password", "roles": []},
    }

    # Logout here; the next request in either process is unauthenticated.
    status, cleared = route_request("POST", "/api/auth/logout", cookie=cookie)
    assert status == 200
    assert isinstance(cleared, CookiePayload)
    assert "Max-Age=0" in (cleared.cookie or "")
    assert route_request("GET", "/api/auth/session", cookie=cookie)[0] == 401
    assert run_in_process(_session_probe(cookie))["status"] == 401


def test_expired_session_is_unauthenticated_in_both_processes(shared_root, password_account) -> None:
    _, payload = login()
    cookie = cookie_of(payload)
    token = cookie.split("=", 1)[1]
    key = f"{auth.SESSIONS_KEY}/{token}.json"
    record = documents.get(shared_root, key)
    assert record is not None
    expired = {**record, "expires": time.time() - 1}

    # This process meets the expired record (and prunes it)...
    documents.put(shared_root, key, expired)
    assert route_request("GET", "/api/auth/session", cookie=cookie)[0] == 401

    # ...and so does the other one, against an expired record of its own read.
    documents.put(shared_root, key, expired)
    assert run_in_process(_session_probe(cookie))["status"] == 401
    assert documents.get(shared_root, key) is None
 

# --- 2.2: failed-attempt counters -------------------------------------------


def test_attempt_limit_counts_across_control_plane_processes(shared_root, password_account) -> None:
    # Three failures here...
    for _ in range(3):
        status, payload = login(password="wrong")
        assert (status, payload["error"]["code"]) == (401, "invalid_credentials")

    # ...two more through process B: the limit is reached exactly once, and
    # B itself is already refused during the cool-down (throttled).
    assert run_in_process(_throttle_probe(failed=2, final_password=PASSWORD)) == [
        "invalid_credentials",
        "invalid_credentials",
        "throttled",
    ]

    # The cool-down holds here as well, whatever credentials arrive.
    status, payload = login()
    assert (status, payload["error"]["code"]) == (429, "throttled")

    record = documents.get(shared_root, auth._failure_key(CLIENT, "dev"))
    assert record is not None
    assert record["blocked_until"] > time.time()


def test_a_clean_sign_in_clears_the_attempt_key(shared_root, password_account) -> None:
    for _ in range(3):
        assert login(password="wrong")[0] == 401
    key = auth._failure_key(CLIENT, "dev")
    record = documents.get(shared_root, key)
    assert record is not None
    assert record["failures"] == 3

    # A clean sign-in forgets the key...
    assert login()[0] == 200
    assert documents.get(shared_root, key) is None

    # ...so counting starts fresh: five more failures through process B stay
    # failures (an uncleared key would have tripped the limit mid-way).
    assert run_in_process(_throttle_probe(failed=4, final_password="wrong")) == ["invalid_credentials"] * 5


# --- 2.3: OIDC sign-in state -------------------------------------------------


def test_authorize_through_one_process_callback_through_another(shared_root, monkeypatch) -> None:
    _oidc_env(monkeypatch)
    _stub_discovery(monkeypatch)
    state, nonce = _start_authorize(next_url="%2Fruns%2F7")

    outcome = run_in_process(_oidc_callback_script(state, nonce))[0]
    assert outcome["redirect"] == "/runs/7"
    assert outcome["token"]

    # The session process B established is honored here.
    cookie = f"{auth.COOKIE_NAME}={outcome['token']}"
    assert route_request("GET", "/api/auth/session", cookie=cookie) == (
        200,
        {"subject": "alice@example.com", "method": "oidc", "roles": []},
    )


def test_consumed_state_fails_through_either_process(shared_root, monkeypatch) -> None:
    _oidc_env(monkeypatch)
    _stub_discovery(monkeypatch)
    state, nonce = _start_authorize()

    first, replay = run_in_process(_oidc_callback_script(state, nonce, repeats=2))
    assert first["redirect"] == "/jobs"
    assert first["token"]
    assert (replay["redirect"], replay["token"]) == (oidc.LOGIN_ERROR_PATH, None)

    # Replaying through this process fails too: the store no longer has it.
    status, landing = route_request("GET", f"/api/auth/oidc/callback?code=authcode&state={state}")
    assert status == 302
    assert redirect_of(landing).location == oidc.LOGIN_ERROR_PATH
    assert redirect_of(landing).cookie is None


def test_expired_state_fails_through_either_process(shared_root, monkeypatch) -> None:
    _oidc_env(monkeypatch)
    _stub_discovery(monkeypatch)

    state, nonce = _start_authorize()
    _expire_state(shared_root, state)
    outcome = run_in_process(_oidc_callback_script(state, nonce))[0]
    assert (outcome["redirect"], outcome["token"]) == (oidc.LOGIN_ERROR_PATH, None)

    state, _nonce = _start_authorize()
    _expire_state(shared_root, state)
    status, landing = route_request("GET", f"/api/auth/oidc/callback?code=authcode&state={state}")
    assert status == 302
    assert redirect_of(landing).location == oidc.LOGIN_ERROR_PATH
    assert redirect_of(landing).cookie is None
