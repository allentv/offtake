"""Authentication primitives: sessions, accounts, attempt throttling.

Implements add-login designs D2 (server-side sessions) and D3 (password
accounts as verifier lines) together with add-ha-control-plane D2:
sessions and failed-attempt counters are store records under
``control-plane/``, so every process serving the control plane honors
them — one store read per authenticated request, expiry as data.

Nothing here logs or returns a password or a verifier: accounts hold only
``(iterations, salt, digest)`` and every comparison is constant-time.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any

from . import artifacts, documents

log = logging.getLogger(__name__)

SESSION_TTL_ENV = "OFFTAKE_SESSION_TTL"
USERS_FILE_ENV = "OFFTAKE_USERS_FILE"
AUTH_USERS_ENV = "OFFTAKE_AUTH_USERS"
COOKIE_NAME = "offtake_session"
DEFAULT_SESSION_TTL = 24 * 60 * 60  # D2: absolute TTL, default 24h.

# D3: failed-attempt limiter — after THROTTLE_LIMIT failures the
# (client, username) key cannot attempt again for THROTTLE_COOLDOWN seconds.
THROTTLE_LIMIT = 5
THROTTLE_COOLDOWN = 60

# Verifier line format (D3): <user>:pbkdf2_sha256$<iterations>$<salt-hex>$<digest-hex>
VERIFIER_ALGORITHM = "pbkdf2_sha256"

# add-ha-control-plane D2: both record families live under the store root
# (resolved the way rbac.py resolves its store), keyed so any process can
# serve any request.
# session token -> {subject, method, expires: epoch seconds}
SESSIONS_KEY = "control-plane/sessions"
# sha256(client + NUL + username) -> {client, username, failures, blocked_until}
FAILURES_KEY = "control-plane/login-failures"


def _store_key(prefix: str, segment: str) -> str | None:
    """``<prefix>/<segment>.json`` when ``segment`` has our own token shape.

    Cookie and query values reach the store verbatim, so this check is
    what keeps them from naming some other record: only ``token_urlsafe``
    output passes, anything path-like or oversized answers None.
    """
    if not segment or len(segment) > 128 or not segment.isascii():
        return None
    if any(not (ch.isalnum() or ch in "-_") for ch in segment):
        return None
    return f"{prefix}/{segment}.json"


def _prune(root: Path | str, key: str) -> None:
    """Best-effort record cleanup — a prune failure never fails the request."""
    try:
        documents.delete(root, key)
    except (OSError, artifacts.ArtifactStoreError) as exc:
        log.warning("could not prune %s: %s", key, exc)


def session_ttl() -> int:
    """Absolute session lifetime in seconds (`OFFTAKE_SESSION_TTL`)."""
    raw = os.environ.get(SESSION_TTL_ENV, "")
    if not raw:
        return DEFAULT_SESSION_TTL
    try:
        ttl = int(raw)
    except ValueError:
        log.warning("%s=%r is not a number of seconds; using %ss", SESSION_TTL_ENV, raw, DEFAULT_SESSION_TTL)
        return DEFAULT_SESSION_TTL
    return max(ttl, 1)


def create_session(subject: str, method: str) -> str:
    """Issue a session token (D2): a store record any process can read.

    Expiry lives in the record, so nothing sweeps on creation — the read
    path prunes expired keys as it meets them (add-ha D2).
    """
    root = artifacts.artifacts_root()
    record = {"subject": subject, "method": method, "expires": time.time() + session_ttl()}
    while True:
        token = secrets.token_urlsafe(32)
        try:
            documents.create_if_absent(root, f"{SESSIONS_KEY}/{token}.json", record)
        except documents.AlreadyExists:
            continue  # token collision (astronomically rare): mint another
        return token


def session_cookie(token: str) -> str:
    """Set-Cookie value for a live session (HttpOnly, absolute Max-Age)."""
    return f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={session_ttl()}"


def clear_cookie() -> str:
    """Set-Cookie value that revokes the cookie in the browser (logout)."""
    return f"{COOKIE_NAME}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"


def _token_from_cookie(cookie: str | None) -> str | None:
    if not cookie:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie)
    except CookieError:
        return None
    morsel = jar.get(COOKIE_NAME)
    return str(morsel.value) if morsel is not None else None


def session_from_cookie(cookie: str | None) -> dict[str, Any] | None:
    """Live session for this Cookie header, or None (absent or expired).

    Exactly one store read per request; absent and expired answer the
    same, and an expired key is deleted as it is met (opportunistic
    prune — expiry is data, so no sweeper exists).
    """
    token = _token_from_cookie(cookie)
    key = _store_key(SESSIONS_KEY, token) if token is not None else None
    if key is None:
        return None
    root = artifacts.artifacts_root()
    try:
        session = documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("session record corrupt at %s — treating as unauthenticated: %s", key, exc)
        return None
    if session is None:
        return None
    expires = session.get("expires")
    if not isinstance(expires, (int, float)) or expires <= time.time():
        _prune(root, key)
        return None
    return session


def destroy_session(cookie: str | None) -> None:
    """Logout: delete whatever session the cookie names (idempotent)."""
    token = _token_from_cookie(cookie)
    key = _store_key(SESSIONS_KEY, token) if token is not None else None
    if key is not None:
        documents.delete(artifacts.artifacts_root(), key)


def _failure_key(client: str | None, username: str) -> str:
    """Counter record key — the pair hashed, so any client/username pair
    (arbitrary request data) stays exactly one safe store segment."""
    pair = f"{client or '-'}\x00{username}".encode()
    return f"{FAILURES_KEY}/{hashlib.sha256(pair).hexdigest()}.json"


def throttle_retry_after(client: str | None, username: str) -> float | None:
    """Seconds this key must still wait, or None when attempts are allowed."""
    root = artifacts.artifacts_root()
    key = _failure_key(client, username)
    try:
        state = documents.get(root, key)
    except documents.CorruptDocument as exc:
        log.warning("failure counter corrupt at %s — starting fresh: %s", key, exc)
        return None
    if state is None:
        return None
    blocked_until = state.get("blocked_until", 0.0)
    if not isinstance(blocked_until, (int, float)) or blocked_until <= 0:
        return None
    remaining = blocked_until - time.time()
    if remaining <= 0:
        # Cool-down over: the key starts fresh (design D3 documents the
        # reset; the count that triggered the block already rolled over).
        _prune(root, key)
        return None
    return float(remaining)


def record_failure(client: str | None, username: str) -> None:
    """One failed attempt, written through D1's ``update()`` retry loop so
    counts accumulate correctly across control-plane processes."""
    root = artifacts.artifacts_root()
    key = _failure_key(client, username)

    def bump(state: dict[str, Any] | None) -> dict[str, Any]:
        failures = 1 if state is None else int(state["failures"]) + 1
        blocked_until = 0.0 if state is None else float(state["blocked_until"])
        if failures >= THROTTLE_LIMIT:
            failures = 0
            blocked_until = time.time() + THROTTLE_COOLDOWN
        return {
            "client": client or "-",
            "username": username,
            "failures": failures,
            "blocked_until": blocked_until,
        }

    try:
        documents.update(root, key, bump)
    except documents.CorruptDocument as exc:
        # Unreadable counter reads as fresh (role-store policy): overwrite and heal.
        log.warning("failure counter corrupt at %s — resetting: %s", key, exc)
        documents.put(root, key, bump(None))


def clear_failures(client: str | None, username: str) -> None:
    """A clean sign-in forgets the key (idempotent)."""
    documents.delete(artifacts.artifacts_root(), _failure_key(client, username))


def parse_verifier_line(line: str) -> tuple[str, int, bytes, bytes]:
    """Parse one ``user:pbkdf2_sha256$iterations$salt$digest`` line (D3).

    Raises ValueError for anything else — malformed configuration is
    rejected at the parse boundary, never guessed at.
    """
    name, separator, rest = line.strip().partition(":")
    if not separator or not name:
        raise ValueError("expected <user>:pbkdf2_sha256$<iterations>$<salt>$<digest>")
    parts = rest.split("$")
    if len(parts) != 4 or parts[0] != VERIFIER_ALGORITHM:
        raise ValueError(f"unsupported verifier format for user {name!r}")
    iterations_raw, salt_hex, digest_hex = parts[1], parts[2], parts[3]
    try:
        iterations = int(iterations_raw)
        salt = bytes.fromhex(salt_hex)
        digest = bytes.fromhex(digest_hex)
    except ValueError:
        raise ValueError(f"malformed verifier for user {name!r}") from None
    if iterations < 1 or not salt or not digest:
        raise ValueError(f"malformed verifier for user {name!r}")
    return name, iterations, salt, digest


def _verifier_lines() -> list[str]:
    lines: list[str] = []
    path = os.environ.get(USERS_FILE_ENV, "")
    if path:
        try:
            lines.extend(Path(path).read_text().splitlines())
        except OSError as exc:
            log.warning("%s=%s unreadable: %s", USERS_FILE_ENV, path, exc)
    env = os.environ.get(AUTH_USERS_ENV, "")
    if env:
        lines.extend(env.splitlines())
    return lines


def load_accounts() -> dict[str, tuple[int, bytes, bytes]]:
    """username -> (iterations, salt, digest), from file and env (D3).

    Malformed lines are skipped with a warning: a typo must not take the
    server down, but it must never be silently treated as valid either.
    """
    accounts: dict[str, tuple[int, bytes, bytes]] = {}
    for line in _verifier_lines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            name, iterations, salt, digest = parse_verifier_line(line)
        except ValueError as exc:
            log.warning("skipping malformed account line: %s", exc)
            continue
        accounts[name] = (iterations, salt, digest)
    return accounts


def verify_password(username: str, password: str) -> bool:
    """Constant-time verifier check; unknown accounts fail like wrong ones."""
    account = load_accounts().get(username)
    if account is None:
        return False
    iterations, salt, digest = account
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return hmac.compare_digest(candidate, digest)


def accounts_configured() -> bool:
    return bool(load_accounts())
