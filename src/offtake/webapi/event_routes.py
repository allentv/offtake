"""The signed CI event ingress route (add-ci-event-ingress D1).

Public to the guard — the delivery authenticates per-request with the HMAC
signature inside :func:`offtake.events.handle_event`, which also owns the
content-type gate, so the rejection taxonomy stays in one ordered pipeline.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, Depends, Request

from ..events import handle_event
from .models import ERROR_RESPONSES, EventAccepted, EventEnvelopeRequest, json_request
from .payloads import to_response
from .seams import raw_body, store_root_of

router = APIRouter(responses=ERROR_RESPONSES)


@router.post(
    "/api/events",
    response_model=EventAccepted,
    openapi_extra=json_request(EventEnvelopeRequest),
)
def events_post(request: Request, body: bytes | None = Depends(raw_body)):
    headers: Mapping[str, str] = request.headers
    return to_response(*handle_event(headers, body, store_root_of(request)))
