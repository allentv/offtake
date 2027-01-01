"""The bounded develop-loop routes: compile / preview / freshness (add-develop-preview).

Thin wrappers over :func:`offtake.develop.handle`: this module owns the
bounded body reader (413 before buffering, hard stream cap when the
content-length lies) and the OpenAPI response/request models for the three
endpoints — they live here rather than in ``models.py`` to keep that file
under the repo's 500-line budget. Auth is consumed, not owned: the app-level
guard already resolves the principal fresh per request (developer+ for
``POST /api/develop/*``), so the routes only read its subject.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from .. import develop
from .models import ERROR_RESPONSES, ErrorEnvelope, json_request
from .payloads import ApiError, to_response
from .seams import principal

__all__ = ["router"]

# The uniform envelopes plus the two develop-only bounds (docs: api-docs
# spec wants every reachable status documented).
router = APIRouter(
    responses={
        **ERROR_RESPONSES,
        413: {"model": ErrorEnvelope, "description": "Request body over 64 KiB"},
        504: {"model": ErrorEnvelope, "description": "dbt execution exceeded its timeout"},
    }
)


# --- request bodies (documentation only; develop.validate owns the checks) ---


class DevelopCompileRequest(BaseModel):
    select: str


class DevelopPreviewRequest(BaseModel):
    select: str
    limit: int | None = None


class DevelopFreshnessRequest(BaseModel):
    select: str | None = None


# --- response payloads (exactly the contract's fields) -----------------------


class DevelopError(BaseModel):
    node: str
    message: str


class DevelopCompileOk(BaseModel):
    ok: Literal[True]
    select: str
    node: str
    environment: str
    compiled_sql: str
    duration_seconds: float


class DevelopSelectFail(BaseModel):
    """The ok:false shape shared by compile and preview."""

    ok: Literal[False]
    select: str
    errors: list[DevelopError]
    duration_seconds: float


class DevelopPreviewOk(BaseModel):
    ok: Literal[True]
    select: str
    node: str
    environment: str
    rows: list[dict[str, Any]]
    row_count: int
    limit: int
    truncated: bool
    duration_seconds: float


class FreshnessOutcome(BaseModel):
    source: str
    status: Literal["pass", "warn", "error"]


class DevelopFreshnessOk(BaseModel):
    ok: Literal[True]
    results: list[FreshnessOutcome]
    duration_seconds: float


class DevelopFreshnessFail(BaseModel):
    ok: Literal[False]
    errors: list[DevelopError]
    duration_seconds: float


# --- body reading (the 64 KiB cap, enforced before any buffering) ------------


async def develop_body(request: Request) -> bytes | None:
    """The request body under the 64 KiB cap, else 413 before it is buffered.

    Content-Length over the cap rejects outright; a lying or absent
    content-length still cannot push the buffer past the cap because the
    stream is read in checked chunks. A body the guard already cached
    (device signature verification) is re-checked, never re-read.
    """
    message = f"request body exceeds {develop.MAX_BODY_BYTES} bytes"
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > develop.MAX_BODY_BYTES:
        raise ApiError(413, "request_too_large", message)
    cached = getattr(request, "_body", None)
    if cached is not None:
        if len(cached) > develop.MAX_BODY_BYTES:
            raise ApiError(413, "request_too_large", message)
        return cached or None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > develop.MAX_BODY_BYTES:
            raise ApiError(413, "request_too_large", message)
        chunks.append(chunk)
    return b"".join(chunks) or None


def _subject(request: Request) -> str:
    identity = principal(request)
    if identity is None:  # the guard's invariant: a guarded route always resolved one
        raise ApiError(401, "unauthorized", "authentication required")
    return identity.subject


# --- the three POST-only endpoints -------------------------------------------


@router.post(
    "/api/develop/compile",
    response_model=DevelopCompileOk | DevelopSelectFail,
    openapi_extra=json_request(DevelopCompileRequest),
)
def compile_route(request: Request, body: bytes | None = Depends(develop_body)):
    return to_response(*develop.handle("compile", body, _subject(request)))


@router.post(
    "/api/develop/preview",
    response_model=DevelopPreviewOk | DevelopSelectFail,
    openapi_extra=json_request(DevelopPreviewRequest),
)
def preview_route(request: Request, body: bytes | None = Depends(develop_body)):
    return to_response(*develop.handle("preview", body, _subject(request)))


@router.post(
    "/api/develop/freshness",
    response_model=DevelopFreshnessOk | DevelopFreshnessFail,
    openapi_extra=json_request(DevelopFreshnessRequest),
)
def freshness_route(request: Request, body: bytes | None = Depends(develop_body)):
    return to_response(*develop.handle("freshness", body, _subject(request)))
