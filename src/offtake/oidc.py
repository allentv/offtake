"""OIDC authorization-code sign-in with PKCE (add-login design D4).

Generic by construction: endpoints and behavior come from the provider's
discovery document, so Keycloak, Okta, Google and Azure AD need no
provider-specific code. The ID token's RS256 signature is verified with
PyJWT — the deliberate stdlib-first amendment recorded in AGENTS.md —
while discovery, PKCE and the token exchange stay stdlib urllib.

Configuration (all environment):
  OFFTAKE_OIDC_ISSUER         issuer base URL (required to enable OIDC)
  OFFTAKE_OIDC_CLIENT_ID      OAuth client id (required to enable OIDC)
  OFFTAKE_OIDC_CLIENT_SECRET  client secret, when the provider issues one
  OFFTAKE_OIDC_SCOPES         space-separated (default: openid profile email)
  OFFTAKE_OIDC_REDIRECT_URI   registered callback
                              (default http://localhost:8081/api/auth/oidc/callback)

Pending auth requests are store records under ``control-plane/``
(``AUTH_REQUEST_TTL`` honored at the callback — add-ha-control-plane D2),
so a callback served by any process consumes the state exactly once; the
discovery/JWKS caches stay process-local (add-ha D7 — pure caches).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, cast

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from . import artifacts, auth, documents

log = logging.getLogger(__name__)

ISSUER_ENV = "OFFTAKE_OIDC_ISSUER"
CLIENT_ID_ENV = "OFFTAKE_OIDC_CLIENT_ID"
CLIENT_SECRET_ENV = "OFFTAKE_OIDC_CLIENT_SECRET"
SCOPES_ENV = "OFFTAKE_OIDC_SCOPES"
REDIRECT_URI_ENV = "OFFTAKE_OIDC_REDIRECT_URI"
DEFAULT_REDIRECT_URI = "http://localhost:8081/api/auth/oidc/callback"
DEFAULT_SCOPES = "openid profile email"

# A started auth request must be completed within this window (PKCE state).
AUTH_REQUEST_TTL = 600

LOGIN_ERROR_PATH = "/login?error=signin_failed"

# Pending state -> {verifier, nonce, next, created} records at
# ``<root>/control-plane/oidc-requests/<state>.json`` (add-ha D2).
AUTH_REQUESTS_KEY = "control-plane/oidc-requests"
_DISCOVERY_CACHE: dict[str, dict[str, Any]] = {}
_JWKS_CACHE: dict[str, Any] = {}


def issuer() -> str:
    return os_env(ISSUER_ENV).rstrip("/")


def client_id() -> str:
    return os_env(CLIENT_ID_ENV)


def os_env(name: str) -> str:
    # Small indirection so tests (and operators) see one read path.
    import os

    return os.environ.get(name, "").strip()


def configured() -> bool:
    return bool(issuer() and client_id())


def redirect_uri() -> str:
    return os_env(REDIRECT_URI_ENV) or DEFAULT_REDIRECT_URI


def scopes() -> str:
    return os_env(SCOPES_ENV) or DEFAULT_SCOPES


def _safe_next(value: str) -> str:
    """Only same-origin absolute paths; anything else lands on /jobs."""
    if value.startswith("/") and not value.startswith("//"):
        return value
    return "/jobs"


def _http_json(url: str, data: bytes | None = None) -> dict[str, Any]:
    """The module's only network call: GET (discovery, JWKS) or form POST
    (token exchange). Tests stub this — no test ever touches the network."""
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read())
    if not isinstance(payload, dict):
        # Wrong-shaped provider data stays a ValueError: that is how every
        # caller in this codebase classifies malformed upstream payloads.
        raise ValueError(f"provider returned a non-object JSON response from {url}")  # noqa: TRY004
    return payload


def _discover() -> dict[str, Any]:
    base = issuer()
    if base not in _DISCOVERY_CACHE:
        _DISCOVERY_CACHE[base] = _http_json(f"{base}/.well-known/openid-configuration")
    return _DISCOVERY_CACHE[base]


def _discovery_string(discovery: dict[str, Any], key: str) -> str:
    value = discovery.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"discovery document lacks {key}")
    return value


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)  # 43 chars — RFC 7636 length
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _prune_stale_states() -> None:
    """Drop expired pending states as new ones start — the callback's
    ``created`` check is the enforcement, this only bounds growth."""
    root = artifacts.artifacts_root()
    now = time.time()
    for key in documents.list_keys(root, AUTH_REQUESTS_KEY):
        try:
            record = documents.get(root, key)
        except documents.CorruptDocument:
            record = None
        created = record.get("created") if record is not None else None
        if not isinstance(created, (int, float)) or created + AUTH_REQUEST_TTL < now:
            # Corrupt reads as expired: an unusable state is removed here too.
            auth._prune(root, key)


def start(next_url: str) -> str:
    """Build the provider authorization URL (design D4); never raises —
    a broken provider setup returns the login screen with an error."""
    if not configured():
        return LOGIN_ERROR_PATH
    try:
        discovery = _discover()
        nonce = secrets.token_urlsafe(32)
        verifier, challenge = _pkce_pair()
        _prune_stale_states()
        record = {
            "verifier": verifier,
            "nonce": nonce,
            "next": _safe_next(next_url),
            "created": time.time(),
        }
        while True:
            state = secrets.token_urlsafe(32)
            try:
                documents.create_if_absent(
                    artifacts.artifacts_root(), f"{AUTH_REQUESTS_KEY}/{state}.json", record
                )
                break
            except documents.AlreadyExists:
                continue  # create-if-absent discipline: regenerate a colliding 256-bit state
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": client_id(),
                "redirect_uri": redirect_uri(),
                "scope": scopes(),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{_discovery_string(discovery, 'authorization_endpoint')}?{query}"
    except (OSError, ValueError, KeyError) as exc:
        log.warning("oidc start failed: %s", exc)
        return LOGIN_ERROR_PATH


def _first(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0] if values else None


def _exchange(code: str, auth_request: dict[str, Any]) -> dict[str, Any]:
    """Token exchange + ID-token validation (design D4). Raises on failure."""
    discovery = _discover()
    client_secret = os_env(CLIENT_SECRET_ENV)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": client_id(),
        "code_verifier": auth_request["verifier"],
    }
    if client_secret:
        form["client_secret"] = client_secret
    tokens = _http_json(_discovery_string(discovery, "token_endpoint"), urllib.parse.urlencode(form).encode())
    id_token = tokens.get("id_token")
    if not isinstance(id_token, str) or not id_token:
        raise ValueError("token response lacks id_token")
    return _validate_id_token(id_token, discovery, str(auth_request["nonce"]))


def _jwks(discovery: dict[str, Any]) -> Any:
    uri = _discovery_string(discovery, "jwks_uri")
    if uri not in _JWKS_CACHE:
        _JWKS_CACHE[uri] = _http_json(uri)
    return _JWKS_CACHE[uri]


def _validate_id_token(id_token: str, discovery: dict[str, Any], nonce: str) -> dict[str, Any]:
    """RS256 signature + iss/aud/exp (PyJWT), then the nonce binding."""
    header = jwt.get_unverified_header(id_token)
    kid = header.get("kid")
    keys = _jwks(discovery).get("keys")
    if not isinstance(keys, list):
        raise ValueError("JWKS document lacks keys")  # noqa: TRY004 - malformed provider payload
    matches = [key for key in keys if not kid or key.get("kid") == kid]
    if not matches:
        raise ValueError("no matching JWKS key")
    # from_jwk's stub unions in the private-key type; a JWKS entry is
    # public material, and decode only ever verifies with it here.
    public_key = cast(rsa.RSAPublicKey, RSAAlgorithm.from_jwk(json.dumps(matches[0])))
    claims = jwt.decode(
        id_token,
        public_key,
        algorithms=["RS256"],
        issuer=issuer(),
        audience=client_id(),
        options={"require": ["exp", "iss", "aud"]},
    )
    if claims.get("nonce") != nonce:
        raise ValueError("nonce mismatch")
    return claims


def _consume_state(state: str) -> dict[str, Any] | None:
    """Read-and-delete the pending auth request: single use, in any process.

    The delete's answer decides the race — whoever removed the record owns
    the state. Consumed, expired, corrupt, or path-shaped states all fail
    closed to None (add-ha-control-plane D2).
    """
    key = auth._store_key(AUTH_REQUESTS_KEY, state)
    if key is None:
        return None
    root = artifacts.artifacts_root()
    try:
        record = documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("oidc auth request corrupt at %s: %s", key, exc)
        record = None
    if not documents.delete(root, key):
        return None  # another process consumed it first (or it never existed)
    if record is None:
        return None
    created = record.get("created")
    if not isinstance(created, (int, float)) or created + AUTH_REQUEST_TTL < time.time():
        return None  # stale state: the window (AUTH_REQUEST_TTL) has passed
    return record


def callback(query: dict[str, list[str]]) -> tuple[str, str | None]:
    """Handle the provider callback: (login redirect, session token).

    Any error — provider error, unknown/replayed state, failed validation —
    lands on the login screen with no session (login spec).
    """
    state = _first(query, "state")
    code = _first(query, "code")
    provider_error = _first(query, "error")
    # Single use through the store: consumed regardless of outcome, so a
    # state cannot be replayed — in this process or any other.
    auth_request = _consume_state(state) if state else None
    if provider_error or auth_request is None or not code:
        if provider_error:
            log.warning("oidc provider returned error: %s", provider_error)
        return LOGIN_ERROR_PATH, None
    try:
        claims = _exchange(code, auth_request)
    except (urllib.error.URLError, OSError, ValueError, KeyError, jwt.PyJWTError) as exc:
        # Never log the code or token — only why validation failed.
        log.warning("oidc callback rejected: %s", exc)
        return LOGIN_ERROR_PATH, None
    subject = claims.get("preferred_username") or claims.get("email") or claims.get("sub")
    if not isinstance(subject, str) or not subject:
        log.warning("oidc id token carries no usable subject claim")
        return LOGIN_ERROR_PATH, None
    token = auth.create_session(subject, "oidc")
    return str(auth_request["next"]), token
