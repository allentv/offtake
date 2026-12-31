"""Device proof-of-possession: keypairs and canonical request signing (add-dev-proxy D2).

One shared module for the CLI and the server: the CLI signs every stack-bound
request end-to-end (the proxy only copies headers through), and the server
verifies the signature against the public key stored in the device grant.
Claims are exactly ``{device_id, method, path, body_sha256, ts}`` — identity
material only, never authorization state.

RSA/RS256 via PyJWT's ``[crypto]`` extra: the flagged dependency amendment
add-login started for OIDC id-token verification, extended here for device
signing (proposal Impact, design D2).
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

DEVICE_ID_HEADER = "X-Offtake-Device-Id"
DEVICE_AUTH_HEADER = "X-Offtake-Device-Auth"
SIGNATURE_ALGORITHM = "RS256"
# Freshness window (design D2): generous for one network; a skewed clock
# fails as a clean 401, never as an authorization bypass.
SIGNATURE_WINDOW_S = 30

DEV_STATE_DIR_ENV = "OFFTAKE_DEV_STATE_DIR"
DEFAULT_DEV_STATE_DIR = "~/.local/state/offtake/dev"

CLAIM_NAMES = ("device_id", "method", "path", "body_sha256", "ts")


class DeviceAuthError(Exception):
    """A device signature or one of its claims failed verification (→ 401 envelope)."""


def dev_state_dir() -> Path:
    """Local device state dir: ``OFFTAKE_DEV_STATE_DIR`` or the XDG-style default.

    Resolution only — callers create it (0700) when they write state.
    """
    raw = os.environ.get(DEV_STATE_DIR_ENV, "").strip()
    return Path(raw).expanduser() if raw else Path(DEFAULT_DEV_STATE_DIR).expanduser()


def generate_keypair() -> tuple[str, str]:
    """A fresh RSA keypair as ``(private_pem, public_pem)`` (PKCS8 / SPKI)."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = (
        private_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    return private_pem, public_pem


def load_public_key(public_key_pem: str):
    """Parse a PEM public key; raises ValueError on malformed input."""
    return serialization.load_pem_public_key(public_key_pem.encode("ascii"))


def fingerprint(public_key_pem: str) -> str:
    """sha256 hex of the public key's DER (SPKI) — the identity shown for approval."""
    der = load_public_key(public_key_pem).public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()


def canonical_path(target: str) -> str:
    """The request target as the claim covers it: path plus query, never fragment.

    Both sides call this — the CLI on the URL it is about to send, the server
    on the request-target it received — so a modified path or query fails
    verification (design D2, replay-with-modification kill).
    """
    try:
        parts = urlsplit(target)
    except ValueError:
        # Same fallback route_request applies to a malformed target: treat the
        # raw string up to the first "?" as the path so both sides agree.
        return target.partition("?")[0]
    path = parts.path or "/"
    return f"{path}?{parts.query}" if parts.query else path


def body_digest(body: bytes | None) -> str:
    """sha256 hex of the raw body; no body hashes as the empty string."""
    return hashlib.sha256(body or b"").hexdigest()


def _header(headers: Mapping[str, str], name: str) -> str | None:
    """Header lookup that tolerates dict tests and case-insensitive Message maps."""
    value = headers.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    for key, candidate in headers.items():
        if key.lower() == lowered:
            return candidate
    return None


def sign_request(
    method: str,
    target: str,
    body: bytes | None,
    device_id: str,
    private_key_pem: str,
) -> dict[str, str]:
    """The two auth headers carrying one request's signature (design D2)."""
    claims = {
        "device_id": device_id,
        "method": method.upper(),
        "path": canonical_path(target),
        "body_sha256": body_digest(body),
        "ts": int(time.time()),
    }
    token = jwt.encode(claims, private_key_pem, algorithm=SIGNATURE_ALGORITHM)
    return {DEVICE_ID_HEADER: device_id, DEVICE_AUTH_HEADER: token}


def verify_request(
    headers: Mapping[str, str],
    method: str,
    target: str,
    body: bytes | None,
    public_key_pem: str,
    now: float | None = None,
) -> str:
    """Verify a signed request against the grant's public key.

    Returns the signature's ``device_id`` (the caller still matches it against
    the grant); raises :class:`DeviceAuthError` for a missing/unknown/forged
    signature, a claim that does not match this very request, or a timestamp
    outside the ±30 s window.
    """
    device_id = _header(headers, DEVICE_ID_HEADER)
    token = _header(headers, DEVICE_AUTH_HEADER)
    if not device_id:
        raise DeviceAuthError(f"missing {DEVICE_ID_HEADER} header")
    if not token:
        raise DeviceAuthError(f"missing {DEVICE_AUTH_HEADER} header")
    try:
        claims = jwt.decode(token, public_key_pem, algorithms=[SIGNATURE_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise DeviceAuthError(f"invalid device signature: {exc}") from None
    if not isinstance(claims, dict):
        raise DeviceAuthError("device signature claims must be a JSON object")
    if claims.get("device_id") != device_id:
        raise DeviceAuthError("device signature does not match the device id header")
    if claims.get("method") != method.upper():
        raise DeviceAuthError("device signature does not match the request method")
    if claims.get("path") != canonical_path(target):
        raise DeviceAuthError("device signature does not match the request path")
    if claims.get("body_sha256") != body_digest(body):
        raise DeviceAuthError("device signature does not match the request body")
    try:
        ts = float(claims["ts"])
    except (KeyError, TypeError, ValueError):
        raise DeviceAuthError("device signature is missing a valid timestamp") from None
    current = time.time() if now is None else now
    if abs(current - ts) > SIGNATURE_WINDOW_S:
        raise DeviceAuthError("device signature timestamp is outside the accepted window")
    return device_id
