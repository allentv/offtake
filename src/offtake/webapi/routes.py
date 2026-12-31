"""The in-process ASGI facade: ``route_request`` over the FastAPI app (adopt-fastapi-stack D8).

The stdlib seam signature survives byte-identically — same keyword
arguments (``jobs_file``, ``mount``, ``cookie``, ``body``, ``client``,
``identity``, ``headers``, ``store``, ``workload_fetcher``), same
``(status, payload)`` return, payload classes (``CookiePayload``,
``RedirectPayload``, ``ArtifactPayload``) reconstructed from the response
headers exactly like ``ApiHandler`` used to serialize them. Only the code
underneath changed: an ASGI app driven in-process, no socket, no threads.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import rbac
from .app import get_app
from .payloads import ArtifactPayload, CookiePayload, Json, RedirectPayload

__all__ = ["route_request"]


def _scope(
    method: str,
    target: str,
    *,
    cookie: str | None,
    client: str | None,
    headers: Mapping[str, str] | None,
    jobs_file: Path | None,
    mount: Path | None,
    identity: rbac.Identity | None,
    store: Any,
    workload_fetcher: Any,
    body: bytes | None,
) -> dict[str, Any]:
    try:
        parts = urlsplit(target)
        path, query = parts.path, parts.query
    except ValueError:
        # A malformed request-target must still reach the guard: fall back
        # to the raw target as a path, so it classifies as undeclared —
        # admin — instead of crashing first (dev-proxy fail-closed rule).
        path, _, query = target.partition("?")
    header_pairs: list[tuple[bytes, bytes]] = []
    if headers is not None:
        header_pairs.extend(
            (name.lower().encode("latin-1"), str(value).encode("latin-1"))
            for name, value in headers.items()
        )
    if cookie is not None and not any(name == b"cookie" for name, _ in header_pairs):
        header_pairs.append((b"cookie", cookie.encode("latin-1")))
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii", "replace"),
        # UTF-8, not latin-1: Starlette decodes the query back to str as
        # UTF-8, and the stdlib seam carried a plain str query all along —
        # arbitrary Unicode must round-trip exactly (property-tested).
        "query_string": query.encode("utf-8"),
        "root_path": "",
        "headers": header_pairs,
        "client": (client, 0) if client is not None else None,
        "server": ("127.0.0.1", 8081),
        # Every seam the stdlib keyword arguments carried (D8).
        "state": {
            "jobs_file": jobs_file,
            "mount": mount,
            "credential_store": store,
            "workload_fetcher": workload_fetcher,
            "forced_identity": identity,
            "raw_target": target,
            "body": body,
        },
    }


async def _drive(scope: dict[str, Any], body: bytes | None) -> list[Any]:
    messages: list[Any] = []
    delivered = False

    async def receive() -> MutableMapping[str, Any]:
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": body or b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        messages.append(message)

    await get_app()(scope, receive, send)
    return messages


def _decode(status: int, headers: dict[bytes, bytes], body: bytes) -> Json:
    if status == 302:
        location = headers.get(b"location", b"").decode("latin-1")
        cookie = headers.get(b"set-cookie")
        return RedirectPayload(location, cookie.decode("latin-1") if cookie else None)
    if not body:
        return {}
    if headers.get(b"content-type", b"").startswith(b"text/html"):
        # The interactive docs page (api-docs): the facade's contract stays
        # ``dict`` — non-JSON bodies surface under their one key.
        return {"html": body.decode("utf-8")}
    try:
        data = json.loads(body)
    except ValueError:
        raise ValueError(f"non-JSON response body: {body[:200]!r}") from None
    disposition = headers.get(b"content-disposition")
    if disposition is not None:
        filename = disposition.decode("latin-1").split('filename="', 1)[1].rsplit('"', 1)[0]
        return ArtifactPayload(data, filename)
    cookie = headers.get(b"set-cookie")
    if cookie is not None:
        return CookiePayload(data, cookie.decode("latin-1"))
    return data


def route_request(
    method: str,
    target: str,
    *,
    jobs_file: Path | None = None,
    mount: Path | None = None,
    cookie: str | None = None,
    body: bytes | None = None,
    client: str | None = None,
    identity: rbac.Identity | None = None,
    headers: Mapping[str, str] | None = None,
    store: Any = None,
    workload_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[int, Json]:
    """Route one request to its (status, JSON payload). No socket I/O.

    Guard order is unchanged (add-machine-credentials D1, add-rbac D1,
    add-dev-proxy D6): an ``Authorization: Bearer`` header wins over any
    session cookie and never falls back; a present device signature is
    verified before the session lookup and never falls back either; then
    session (401), then the route's declared permission (403), then
    dispatch. The guard now lives in :mod:`offtake.webapi.guard` and runs
    inside the app; this function only builds the ASGI scope from the
    seams and reads the response back.
    """
    scope = _scope(
        method,
        target,
        cookie=cookie,
        client=client,
        headers=headers,
        jobs_file=jobs_file,
        mount=mount,
        identity=identity,
        store=store,
        workload_fetcher=workload_fetcher,
        body=body,
    )
    messages = asyncio.run(_drive(scope, body))
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_headers = {name.lower(): value for name, value in start["headers"]}
    payload_bytes = b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    )
    return start["status"], _decode(start["status"], response_headers, payload_bytes)
