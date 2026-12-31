"""Stack HTTP transport shared by the CLI commands.

Credential headers (``api_headers``/``_stack_headers``), one bounded JSON
round-trip per call (``_http_json``), and the runner-topology probe
(``probe_topology``) behind the CI, artifacts, and dev/doctor groups.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

from offtake import deviceauth, devstate

from .cli_core import API_TIMEOUT_S, TOKEN_ENV, TOPOLOGY_PROBE_TIMEOUT_S


class CiTransportError(Exception):
    """A stack HTTP call never completed; the message is printed and the command exits 2."""


def _is_timeout(exc: BaseException | None) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, TimeoutError):
            return True
        reason = getattr(seen, "reason", None)
        seen = reason if isinstance(reason, BaseException) else None
    return False


def _transport_detail(exc: BaseException, timeout: float) -> str:
    if _is_timeout(exc):
        return f"timed out after {timeout:g}s"
    return str(exc) or exc.__class__.__name__


def _failure_detail(status: int, payload: Any) -> str:
    """HTTP status plus the uniform error envelope's message, when the body carries one."""
    message = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            message = error["message"]
    return f"HTTP {status}: {message}" if message else f"HTTP {status}"


def _http_json(method: str, url: str, payload: Any | None = None, timeout: float = API_TIMEOUT_S) -> tuple[int, Any]:
    """One JSON round-trip: ``(status, parsed body or None)``.

    Non-2xx answers come back as statuses (the caller reads the envelope);
    only a request that never completed raises :class:`CiTransportError`.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = _stack_headers(method, url, data)
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read()
        except OSError:
            raw = b""
    except (urllib.error.URLError, OSError) as exc:
        raise CiTransportError(f"{method} {url} failed: {_transport_detail(exc, timeout)}") from None
    if status == 401 and deviceauth.DEVICE_AUTH_HEADER in headers:
        # add-dev-proxy spec ("a rejected identity triggers the re-login flow"):
        # the 401 envelope itself reaches the caller for its own message and
        # exit-2 mapping; the instruction is relayed here, once, and nothing
        # is ever retried with cached credentials.
        print(
            "offtake: the stack rejected this device's grant (401) — run `offtake dev login` to re-register it",
            file=sys.stderr,
        )
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return status, parsed


def probe_topology(api_base: str) -> tuple[bool, str]:
    """The auto rule: one bounded ``GET /api/ci/topology`` attempt (design D5).

    Returns ``(ready, deciding_condition)`` — ready iff the probe answers
    HTTP 200 with both readiness flags true. The decision reads only this
    response: CI-vendor identity never enters it (spec: vendor invisibility).
    """
    url = f"{api_base.rstrip('/')}/api/ci/topology"
    request_headers = _stack_headers("GET", url)
    request = urllib.request.Request(url, headers=request_headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=TOPOLOGY_PROBE_TIMEOUT_S) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read()
    except urllib.error.HTTPError as exc:
        return False, f"probe got HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        if _is_timeout(exc):
            return False, f"probe timed out after {TOPOLOGY_PROBE_TIMEOUT_S:g}s"
        return False, f"stack unreachable ({_transport_detail(exc, TOPOLOGY_PROBE_TIMEOUT_S)})"
    if status == 401 and deviceauth.DEVICE_AUTH_HEADER in request_headers:
        # A rejected grant is a configuration dead-end for stack-backed modes:
        # surface the re-login instruction instead of a bare status.
        return False, "device grant rejected (HTTP 401) — run `offtake dev login`"
    if status != 200:
        return False, f"probe got HTTP {status}"
    try:
        data = json.loads(raw)
    except ValueError:
        return False, "probe body was not JSON"
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("runner_available"), bool)
        or not isinstance(data.get("warehouse_reachable"), bool)
    ):
        return False, "probe body missing readiness fields"
    if not data["runner_available"]:
        return False, "runner unavailable"
    if not data["warehouse_reachable"]:
        return False, "warehouse unreachable"
    return True, "runner available and warehouse reachable"



def api_headers() -> dict[str, str]:
    """Headers for programmatic ui-api calls: Bearer auth from OFFTAKE_TOKEN (unset → {} = no credential)."""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def _stack_headers(method: str, url: str, body: bytes | None = None) -> dict[str, str]:
    """Headers for one stack call: the bearer credential when configured, else the local
    device signature (add-dev-proxy D2) — signed end-to-end by the CLI, so the proxy only
    ever transports the headers. With neither, ``{}`` keeps today's unauthenticated
    behavior byte-identical.
    """
    headers = api_headers()
    if headers:
        return headers  # bearer wins on the server too; a second identity would be noise
    signed = devstate.sign_stack_request(method, url, body)
    if signed:
        headers.update(signed)
    return headers
