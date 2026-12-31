"""Auth-family routes: the guard-exempt namespace (adopt-fastapi-stack D1).

Thin declarative wrappers over the handlers in :mod:`offtake.webapi.auth` —
handlers keep their signatures and their module globals (the
``monkeypatch.setattr(webapi.<module>, ...)`` test seams), the wrappers
supply the seams the stdlib ``_route`` used to pass positionally.
"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote

from fastapi import APIRouter, Depends, Request

from .. import auth, oidc
from .auth import (
    _credential_store,
    _device_decision,
    _device_request_create,
    _device_request_poll,
    _devices_list,
    _devices_revoke,
    _login,
    _logout,
    _session,
    _workload_token,
)
from .models import (
    ERROR_RESPONSES,
    AuthMethods,
    CredentialWithToken,
    DeviceDecision,
    DeviceList,
    DeviceRequestCreate,
    DeviceRequestCreated,
    DeviceRequestStatus,
    DeviceRevoked,
    LoginRequest,
    LoginSuccess,
    LogoutAck,
    SessionInfo,
    WorkloadTokenRequest,
    json_request,
)
from .payloads import RedirectPayload, to_response
from .seams import client_of, raw_body, seam

router = APIRouter(responses=ERROR_RESPONSES)


def _cookie(request: Request) -> str | None:
    return request.headers.get("Cookie")


@router.get("/api/auth/session", response_model=SessionInfo)
def session_route(request: Request):
    return to_response(*_session(_cookie(request)))


@router.post(
    "/api/auth/login",
    response_model=LoginSuccess,
    openapi_extra=json_request(LoginRequest),
)
def login_route(request: Request, body: bytes | None = Depends(raw_body)):
    return to_response(*_login(body, client_of(request)))


@router.post("/api/auth/logout", response_model=LogoutAck)
def logout_route(request: Request):
    return to_response(*_logout(_cookie(request)))


@router.get("/api/auth/methods", response_model=AuthMethods)
def methods_route():
    # Login-screen config state (add-login): which methods can
    # authenticate this deployment — presence only, no config values.
    return to_response(200, {"password": auth.accounts_configured(), "oidc": oidc.configured()})


@router.get(
    "/api/auth/oidc/start",
    responses={302: {"description": "Redirect to the identity provider (empty body)"}},
)
def oidc_start_route(request: Request):
    # Browser navigations: 302 to the provider (add-login D4/D5).
    next_url = parse_qs(request.url.query).get("next", [""])[0]
    return to_response(302, RedirectPayload(oidc.start(next_url)))


@router.get(
    "/api/auth/oidc/callback",
    responses={302: {"description": "Redirect back into the SPA, with the session cookie on success"}},
)
def oidc_callback_route(request: Request):
    # Successful round trip carries the session cookie on the redirect
    # back into the SPA; every failure lands on /login without one.
    location, token = oidc.callback(parse_qs(request.url.query))
    return to_response(302, RedirectPayload(location, auth.session_cookie(token) if token else None))


@router.post(
    "/api/auth/device-requests",
    response_model=DeviceRequestCreated,
    openapi_extra=json_request(DeviceRequestCreate),
)
def device_request_create_route(request: Request, body: bytes | None = Depends(raw_body)):
    # add-dev-proxy D1: create → poll → decide, all under the guard-exempt
    # auth namespace — session checks live inside the handlers, and the
    # failed-attempt throttle lives in _device_request_create.
    return to_response(*_device_request_create(body, client_of(request)))


@router.get("/api/auth/device-requests/{request_id}", response_model=DeviceRequestStatus)
def device_request_poll_route(request_id: str):
    return to_response(*_device_request_poll(unquote(request_id)))


@router.post("/api/auth/device-requests/{request_id}/approve", response_model=DeviceDecision)
def device_request_approve_route(request: Request, request_id: str):
    return to_response(*_device_decision(unquote(request_id), "approved", _cookie(request)))


@router.post("/api/auth/device-requests/{request_id}/deny", response_model=DeviceDecision)
def device_request_deny_route(request: Request, request_id: str):
    return to_response(*_device_decision(unquote(request_id), "denied", _cookie(request)))


@router.get("/api/auth/devices", response_model=DeviceList)
def devices_list_route(request: Request):
    # add-dev-proxy D1/D5: list own grants (revoked included).
    return to_response(*_devices_list(_cookie(request)))


@router.delete("/api/auth/devices/{device_id}", response_model=DeviceRevoked)
def devices_revoke_route(request: Request, device_id: str):
    # Revoke is an idempotent kill switch; the RBAC admin capability
    # decides who may revoke another subject's device (inside the handler).
    return to_response(*_devices_revoke(unquote(device_id), _cookie(request)))


@router.post(
    "/api/auth/workload-token",
    response_model=CredentialWithToken,
    openapi_extra=json_request(WorkloadTokenRequest),
)
def workload_token_route(request: Request, body: bytes | None = Depends(raw_body)):
    # Auth-exempt namespace (D6): the guard skips it and the handler
    # validates the workload token itself — discovery, JWKS, and the
    # failed-attempt throttle all live in _workload_token.
    store = seam(request, "credential_store")
    return to_response(
        *_workload_token(
            body,
            client_of(request),
            _credential_store() if store is None else store,
            seam(request, "workload_fetcher"),
        )
    )
