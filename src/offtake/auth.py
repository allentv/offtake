"""Authentication primitives: sessions, accounts, attempt throttling.

Implements add-login designs D2 (server-side sessions in memory) and D3
(password accounts as verifier lines). State is process-local by design —
one ``ui-api`` process serves one deployment, and a restart invalidates
every session (documented trade-off).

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

# token -> {subject, method, expires: epoch seconds}
_SESSIONS: dict[str, dict[str, Any]] = {}
# (client, username) -> {failures, blocked_until: epoch seconds}
_FAILURES: dict[tuple[str, str], dict[str, float]] = {}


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
    """Issue a session token (D2); expired sessions drop opportunistically."""
    now = time.time()
    for token in [token for token, session in _SESSIONS.items() if session["expires"] <= now]:
        del _SESSIONS[token]
    token = secrets.token_urlsafe(32)
    _SESSIONS[token] = {"subject": subject, "method": method, "expires": now + session_ttl()}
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
    """Live session for this Cookie header, or None (absent or expired)."""
    token = _token_from_cookie(cookie)
    if token is None:
        return None
    session = _SESSIONS.get(token)
    if session is None:
        return None
    if session["expires"] <= time.time():
        del _SESSIONS[token]
        return None
    return session


def destroy_session(cookie: str | None) -> None:
    """Logout: delete whatever session the cookie names (idempotent)."""
    token = _token_from_cookie(cookie)
    if token is not None:
        _SESSIONS.pop(token, None)


def _failure_key(client: str | None, username: str) -> tuple[str, str]:
    return (client or "-", username)


def throttle_retry_after(client: str | None, username: str) -> float | None:
    """Seconds this key must still wait, or None when attempts are allowed."""
    state = _FAILURES.get(_failure_key(client, username))
    if state is None or state["blocked_until"] <= 0:
        return None
    remaining = state["blocked_until"] - time.time()
    if remaining <= 0:
        # Cool-down over: the key starts fresh (design D3 documents the
        # reset; the count that triggered the block already rolled over).
        state["failures"] = 0
        state["blocked_until"] = 0.0
        return None
    return remaining


def record_failure(client: str | None, username: str) -> None:
    state = _FAILURES.setdefault(_failure_key(client, username), {"failures": 0, "blocked_until": 0.0})
    state["failures"] += 1
    if state["failures"] >= THROTTLE_LIMIT:
        state["failures"] = 0
        state["blocked_until"] = time.time() + THROTTLE_COOLDOWN


def clear_failures(client: str | None, username: str) -> None:
    _FAILURES.pop(_failure_key(client, username), None)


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
