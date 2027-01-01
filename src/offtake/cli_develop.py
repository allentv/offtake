"""``offtake develop compile|preview`` — thin HTTP callers of the stack API (D7).

The develop loop executes server-side: these commands build the documented
JSON body, resolve the endpoint through the precedence ``--endpoint`` >
``OFFTAKE_ENDPOINT`` > a live local proxy (owned by :func:`main`'s
``_apply_endpoint_resolution``), send one authenticated POST, print the
endpoint's response body verbatim, and map it onto the 0/1/2 exit contract.
No local dbt subprocess is ever spawned — warehouse credentials stay
server-side.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any

from offtake import proxy

from .cli_core import API_TIMEOUT_S, EXIT_CONFIG, EXIT_DBT_FAIL, EXIT_OK
from .cli_transport import CiTransportError, _stack_headers, _transport_detail


def _post_raw(url: str, data: bytes, timeout: float = API_TIMEOUT_S) -> tuple[int, bytes]:
    """One raw JSON POST: ``(status, response bytes)``.

    Mirrors ``_http_json``'s error handling: an HTTPError body is still read
    and returned (the caller relays it verbatim), only a request that never
    completed raises :class:`CiTransportError`. Headers come from
    ``_stack_headers`` — the bearer credential or the device signature, never
    warehouse credentials.
    """
    headers = _stack_headers("POST", url, data)
    headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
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
        raise CiTransportError(f"POST {url} failed: {_transport_detail(exc, timeout)}") from None
    return status, raw


def _exit_code(status: int, raw: bytes) -> int:
    """The 0/1/2 contract: 2xx + ``ok: true`` → 0, ``ok: false`` → 1, anything else → 2.

    "Anything else" covers every error envelope (4xx/5xx, even with a parsed
    body), a 2xx body that is not JSON, and a 2xx JSON payload with neither
    boolean ``ok`` — none of which is a success this command may claim.
    """
    if 200 <= status < 300:
        try:
            payload: Any = json.loads(raw)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("ok") is True:
            return EXIT_OK
        if isinstance(payload, dict) and payload.get("ok") is False:
            return EXIT_DBT_FAIL
    return EXIT_CONFIG


def _print_verbatim(raw: bytes) -> None:
    """Write the endpoint's response bytes to stdout as sent, with one trailing newline."""
    text = raw.decode("utf-8", errors="replace")
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")


def _run_develop(args: argparse.Namespace, route: str, payload: dict[str, Any]) -> int:
    """POST one develop body to the resolved endpoint and map the answer onto 0/1/2."""
    if not args.endpoint:
        print(
            "offtake: no stack endpoint resolved — pass --endpoint, set "
            f"{proxy.ENDPOINT_ENV}, or see docs/dev-proxy.md",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    url = f"{args.endpoint.rstrip('/')}/api/develop/{route}"
    data = json.dumps(payload).encode("utf-8")
    try:
        status, raw = _post_raw(url, data)
    except CiTransportError as exc:
        print(f"offtake: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    _print_verbatim(raw)
    return _exit_code(status, raw)


def cmd_develop_compile(args: argparse.Namespace) -> int:
    """``offtake develop compile`` — compile one node server-side (exit 0 ok, 1 dbt errors, 2 otherwise)."""
    return _run_develop(args, "compile", {"select": args.select})


def cmd_develop_preview(args: argparse.Namespace) -> int:
    """``offtake develop preview`` — preview one node's rows server-side (exit 0 ok, 1 dbt errors, 2 otherwise)."""
    payload: dict[str, Any] = {"select": args.select}
    if args.limit is not None:
        payload["limit"] = args.limit
    return _run_develop(args, "preview", payload)
