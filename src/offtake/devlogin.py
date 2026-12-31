"""``offtake dev login``: browser-approved device registration (add-dev-proxy D1, task 4.2).

Flow: create a pending device request → open the approval page → poll the
one-time request to a decision → persist the local identity record. The
HTTP transport is injected rather than imported, keeping this module free
of any ``cli.py`` import cycle; the injected callable may raise for
transport failure, which is reported as an unreachable stack.

Exit codes mirror ``cli.py``'s contract: 0 on approval, 2 on any failure —
``dev login`` never exits 1, that code is reserved for dbt outcomes.
"""

from __future__ import annotations

import getpass
import os
import socket
import sys
import time
import webbrowser
from collections.abc import Callable
from typing import Any

from . import devstate

LOGIN_OK = 0
# Mirrors cli.EXIT_CONFIG (importing cli would cycle): a login failure is a
# configuration problem, never a dbt test/build failure — exit 1 stays reserved.
LOGIN_FAILED = 2

# Mirrors proxy.DEFAULT_UPSTREAM for browser-origin purposes only; the proxy
# module is not imported so this flow stays importable without it.
DEFAULT_UPSTREAM = "http://localhost:8080"

# (method, url, payload=None) -> (status, parsed body); raises on transport failure.
Http = Callable[..., tuple[int, Any]]


def _failure_detail(status: int, payload: Any) -> str:
    """HTTP status plus the uniform error envelope's message (mirrors cli._failure_detail)."""
    message = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            message = error["message"]
    return f"HTTP {status}: {message}" if message else f"HTTP {status}"


def _exception_detail(exc: Exception) -> str:
    return str(exc) or exc.__class__.__name__


def _browser_origin(endpoint: str, base: str) -> str:
    """Where the approval page is reachable from this machine.

    A http(s) endpoint answers the browser directly; a ``unix://`` proxy
    URL does not — there the page lives at the upstream origin the proxy
    forwards to (``OFFTAKE_UPSTREAM``, default ``http://localhost:8080``).
    """
    if endpoint.startswith(("http://", "https://")):
        return base
    return os.environ.get("OFFTAKE_UPSTREAM", DEFAULT_UPSTREAM).rstrip("/")


def run_login(
    endpoint: str,
    *,
    http: Http,
    open_url: Callable[[str], Any] | None = None,
    label: str | None = None,
    poll_interval: float = 1.0,
    timeout: float = 300.0,
) -> int:
    """Register this device against ``endpoint``; LOGIN_OK only after approval."""
    base = endpoint.rstrip("/")
    device = devstate.ensure_device()
    who = label if label is not None else f"{getpass.getuser()}@{socket.gethostname()}"
    payload = {"device_id": device["device_id"], "public_key": device["public_key"], "label": who}
    try:
        status, created = http("POST", f"{base}/api/auth/device-requests", payload)
    except Exception as e:  # noqa: BLE001 — the injected transport may raise any transport error
        print(f"offtake: {endpoint} unreachable: {_exception_detail(e)}", file=sys.stderr)
        return LOGIN_FAILED
    if not 200 <= status < 300:
        print(f"offtake: could not create a device request: {_failure_detail(status, created)}", file=sys.stderr)
        return LOGIN_FAILED
    request_id = created.get("request_id") if isinstance(created, dict) else None
    approval_path = created.get("approval_url") if isinstance(created, dict) else None
    if not (isinstance(request_id, str) and request_id and isinstance(approval_path, str) and approval_path):
        print(
            "offtake: could not create a device request: response carried no request id or approval url",
            file=sys.stderr,
        )
        return LOGIN_FAILED

    url = _browser_origin(endpoint, base) + approval_path
    # Always shown on stderr first: a headless machine can open it by hand.
    print(f"offtake: approve this device in your browser: {url}", file=sys.stderr)
    opener = webbrowser.open if open_url is None else open_url
    try:
        opener(url)
    except Exception:  # noqa: BLE001, S110 — best-effort: the URL is printed and polling continues
        pass

    poll_url = f"{base}/api/auth/device-requests/{request_id}"
    deadline = time.monotonic() + timeout
    while True:
        if time.monotonic() >= deadline:
            print("offtake: device request expired before approval", file=sys.stderr)
            return LOGIN_FAILED
        try:
            status, state = http("GET", poll_url)
        except Exception as e:  # noqa: BLE001 — same injected-transport contract as the create call
            print(f"offtake: {endpoint} unreachable: {_exception_detail(e)}", file=sys.stderr)
            return LOGIN_FAILED
        if status == 404:  # the one-time request is gone: denied-side terminal state
            print("offtake: device request expired before approval", file=sys.stderr)
            return LOGIN_FAILED
        if not 200 <= status < 300:
            print(f"offtake: could not check device request: {_failure_detail(status, state)}", file=sys.stderr)
            return LOGIN_FAILED
        poll_state = state if isinstance(state, dict) else {}
        outcome = poll_state.get("status")
        if outcome == "approved":
            subject = poll_state.get("subject")
            if not isinstance(subject, str) or not subject:
                print("offtake: device approval response carried no subject", file=sys.stderr)
                return LOGIN_FAILED
            devstate.save_identity(
                {
                    "device_id": device["device_id"],
                    "subject": subject,
                    "endpoint": endpoint,  # exactly as the developer gave it
                    "public_key": device["public_key"],
                }
            )
            print(f"offtake: logged in as {subject} (device {who})", file=sys.stderr)
            return LOGIN_OK
        if outcome == "denied":
            print("offtake: device approval denied", file=sys.stderr)
            return LOGIN_FAILED
        if outcome == "expired":
            print("offtake: device request expired before approval", file=sys.stderr)
            return LOGIN_FAILED
        if outcome != "pending":
            print(f"offtake: could not check device request: unexpected status {outcome!r}", file=sys.stderr)
            return LOGIN_FAILED
        time.sleep(poll_interval)
