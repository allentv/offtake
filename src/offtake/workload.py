"""OIDC workload-identity exchange (add-machine-credentials design D6).

``POST /api/auth/workload-token`` swaps a provider-signed workload OIDC
token for an ordinary stored machine credential: discovery document ->
JWKS -> PyJWT RS256 validation of ``iss``/``aud``/``exp`` -> a normal
``store.issue(name="oidc:<sub>", subject=sub, ...)`` so validation,
revocation, and storage are identical to static tokens. Configuration is
read at call time from the environment; the issuer URL alone enables the
endpoint and ``aud`` is only enforced when
``OFFTAKE_WORKLOAD_OIDC_AUDIENCE`` is set — no provider-specific
configuration beyond that (D6).

Deliberate deviation from ``oidc.py``: this module keeps NO module-level
discovery/JWKS cache. Exchanges are rare, and a fresh fetch per exchange
keeps tests isolated — test isolation beats cache hits here, so every
call re-fetches through the injectable ``fetch`` parameter (the default
implementation is stdlib ``urllib``; tests point it at a loopback stub).

Every failure raises :class:`ExchangeError`; the webapi handler maps it
to the uniform 401 envelope.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, cast

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from . import credentials

log = logging.getLogger(__name__)

ISSUER_ENV = "OFFTAKE_WORKLOAD_OIDC_ISSUER"
AUDIENCE_ENV = "OFFTAKE_WORKLOAD_OIDC_AUDIENCE"
SCOPES_ENV = "OFFTAKE_WORKLOAD_OIDC_SCOPES"
SCOPE_CLAIM_ENV = "OFFTAKE_WORKLOAD_OIDC_SCOPE_CLAIM"
TTL_ENV = "OFFTAKE_WORKLOAD_OIDC_TTL"

DEFAULT_SCOPES = "ci:run,artifacts:read"
DEFAULT_TTL = "24h"
DEFAULT_TTL_SECONDS = 24 * 60 * 60

_TTL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_TTL_PATTERN = re.compile(r"^(\d+)([smhd])$")
_SPLIT = re.compile(r"[,\s]+")

# GET JSON: the module's only network call. Tests inject ``fetch`` or point
# the issuer at a loopback stub — no test ever touches the network.
Fetch = Callable[[str], dict[str, Any]]


class ExchangeError(Exception):
    """Any failed exchange: configuration, discovery, validation, claims."""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def issuer() -> str:
    """Configured issuer URL, normalized (trailing slashes stripped)."""
    return _env(ISSUER_ENV).rstrip("/")


def audience() -> str | None:
    """Enforced audience, or None when unset: issuer-only configuration (D6)."""
    return _env(AUDIENCE_ENV) or None


def allowed_scopes() -> frozenset[str]:
    """The configured allowed scope set (`OFFTAKE_WORKLOAD_OIDC_SCOPES`)."""
    raw = _env(SCOPES_ENV) or DEFAULT_SCOPES
    return frozenset(part for part in _SPLIT.split(raw) if part)


def ttl_seconds() -> int:
    """Exchange TTL (`OFFTAKE_WORKLOAD_OIDC_TTL`, ``<int><unit>`` with s/m/h/d)."""
    raw = _env(TTL_ENV) or DEFAULT_TTL
    match = _TTL_PATTERN.match(raw)
    if match is None or int(match.group(1)) < 1:
        log.warning("invalid %s=%r — falling back to %s", TTL_ENV, raw, DEFAULT_TTL)
        return DEFAULT_TTL_SECONDS
    return int(match.group(1)) * _TTL_UNITS[match.group(2)]


def _default_fetch(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read())
    if not isinstance(payload, dict):
        raise ExchangeError(f"non-object JSON from {url}")
    return cast(dict[str, Any], payload)


def _fetch_jwks(issuer_url: str, fetch: Fetch) -> dict[str, Any]:
    """Discovery document -> JWKS document, both through ``fetch``."""
    try:
        discovery = fetch(f"{issuer_url}/.well-known/openid-configuration")
        jwks_uri = discovery.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not jwks_uri:
            raise ExchangeError("discovery document lacks jwks_uri")
        return fetch(jwks_uri)
    except ExchangeError:
        raise
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
        raise ExchangeError(f"discovery or JWKS fetch failed: {exc}") from None


def _verification_key(token: str, jwks: dict[str, Any]) -> rsa.RSAPublicKey:
    """Unverified header for ``kid``/``alg``, then the matching JWKS key.

    ``alg`` is pinned to RS256 here so ``none`` and HMAC tokens are refused
    outright, before any key selection could be tricked by them.
    """
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise ExchangeError(f"token header unreadable: {exc}") from None
    if header.get("alg") != "RS256":
        raise ExchangeError(f"unsupported token alg {header.get('alg')!r}; only RS256 is accepted")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise ExchangeError("token header lacks kid")
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise ExchangeError("JWKS document lacks keys")
    jwk = next((key for key in keys if isinstance(key, dict) and key.get("kid") == kid and key.get("kty") == "RSA"), None)
    if jwk is None:
        raise ExchangeError(f"no JWKS key for kid {kid!r}")
    try:
        # from_jwk's stub unions in the private-key type; a JWKS entry is
        # public material, and decode only ever verifies with it here.
        return cast(rsa.RSAPublicKey, RSAAlgorithm.from_jwk(json.dumps(jwk)))
    except (ValueError, TypeError, jwt.PyJWTError) as exc:
        raise ExchangeError(f"JWKS key unusable: {exc}") from None


def _effective_scopes(claims: dict[str, Any]) -> list[str]:
    """Claim-mapped scopes ∩ allowed ∩ the registry vocabulary (D6).

    The scope claim (when configured AND present) narrows the allowed set;
    an unusable claim value reads as empty (fail closed). Unknown names
    drop silently at the final ``SCOPE_NAMES`` intersection — an empty
    result still issues a credential, which the guard then denies.
    """
    allowed = allowed_scopes()
    claim_name = _env(SCOPE_CLAIM_ENV)
    requested = allowed
    if claim_name and claim_name in claims:
        raw = claims[claim_name]
        if isinstance(raw, str):
            claimed = {part for part in _SPLIT.split(raw) if part}
        elif isinstance(raw, list):
            claimed = {part for part in raw if isinstance(part, str)}
        else:
            claimed = set()
        requested = allowed & claimed
    return sorted(requested & credentials.SCOPE_NAMES)


def exchange(
    token: str,
    *,
    store: credentials.CredentialStore,
    fetch: Fetch | None = None,
) -> tuple[dict[str, Any], str]:
    """Validate ``token`` against the configured issuer and mint a credential.

    Returns ``(metadata, raw token)`` — the token is revealed exactly once,
    like every issuance. Raises :class:`ExchangeError` on every failure.
    """
    issuer_url = issuer()
    if not issuer_url:
        raise ExchangeError(f"{ISSUER_ENV} is not configured")
    if not isinstance(token, str) or not token:
        raise ExchangeError("missing token")
    jwks = _fetch_jwks(issuer_url, fetch if fetch is not None else _default_fetch)
    key = _verification_key(token, jwks)
    aud = audience()
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=issuer_url,
            audience=aud,
            # PyJWT refuses a token carrying `aud` unless a comparison was
            # configured; issuer-only deployments opt out explicitly (D6).
            options={"require": ["exp", "iss", "sub"], "verify_aud": aud is not None},
        )
    except jwt.PyJWTError as exc:
        raise ExchangeError(f"token rejected: {exc}") from None
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise ExchangeError("token carries no usable sub claim")
    expires_at = store.clock() + ttl_seconds()
    metadata, raw = store.issue(f"oidc:{sub}", _effective_scopes(claims), subject=sub, expires_at=expires_at)
    return metadata, raw
