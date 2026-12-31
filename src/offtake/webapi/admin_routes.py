"""Admin routes: roles, audit, credentials, alert settings (adopt-fastapi-stack D1).

Thin declarative wrappers — the handlers in :mod:`offtake.webapi.admin`
keep their signatures and module globals (the ``monkeypatch`` test seams),
the wrappers supply the seams the stdlib ``_route`` used to pass
positionally. The alert routes answer inline exactly as ``_route`` did
(presence booleans only — no env value ever serializes).
"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote

from fastapi import APIRouter, Depends, Request

from .. import alerts
from .admin import (
    _audit_list,
    _credentials_issue,
    _credentials_list,
    _credentials_revoke,
    _credentials_rotate,
    _roles_delete,
    _roles_list,
    _roles_put,
)
from .auth import _credential_store
from .models import (
    ERROR_RESPONSES,
    AlertTestOutcome,
    AuditPage,
    CredentialIssueRequest,
    CredentialList,
    CredentialOnly,
    CredentialWithToken,
    RoleAssignment,
    RoleList,
    RolePutRequest,
    json_request,
)
from .payloads import ApiError, to_response
from .seams import principal, raw_body, seam

router = APIRouter(responses=ERROR_RESPONSES)


def _store(request: Request):
    store = seam(request, "credential_store")
    return _credential_store() if store is None else store


@router.get("/api/roles", response_model=RoleList)
def roles_list_route():
    # add-rbac D6: list — admin-gated by the guard (undeclared -> admin).
    return to_response(*_roles_list())


@router.put(
    "/api/roles/{subject}",
    response_model=RoleAssignment,
    openapi_extra=json_request(RolePutRequest),
)
def roles_put_route(request: Request, subject: str, body: bytes | None = Depends(raw_body)):
    return to_response(*_roles_put(unquote(subject), body, principal(request)))


@router.delete("/api/roles/{subject}", response_model=RoleAssignment)
def roles_delete_route(request: Request, subject: str):
    return to_response(*_roles_delete(unquote(subject), principal(request)))


@router.get("/api/audit", response_model=AuditPage)
def audit_route(request: Request):
    # add-audit-log D5: admin-class read (declared_permission).
    return to_response(*_audit_list(parse_qs(request.url.query)))


@router.get("/api/credentials", response_model=CredentialList)
def credentials_list_route(request: Request):
    return to_response(*_credentials_list(_store(request)))


@router.post(
    "/api/credentials",
    response_model=CredentialWithToken,
    openapi_extra=json_request(CredentialIssueRequest),
)
def credentials_issue_route(request: Request, body: bytes | None = Depends(raw_body)):
    return to_response(*_credentials_issue(body, _store(request)))


@router.post("/api/credentials/{credential_id}/revoke", response_model=CredentialOnly)
def credentials_revoke_route(credential_id: str, request: Request):
    return to_response(*_credentials_revoke(unquote(credential_id), _store(request)))


@router.post("/api/credentials/{credential_id}/rotate", response_model=CredentialWithToken)
def credentials_rotate_route(credential_id: str, request: Request):
    return to_response(*_credentials_rotate(unquote(credential_id), _store(request)))


@router.get("/api/alerts/channels", response_model=dict[str, bool])
def alert_channels_route():
    # Notification settings (add-notification-settings, design D3):
    # presence booleans only — no env value ever serializes.
    return to_response(200, alerts.configured_channels())


@router.post("/api/alerts/test", response_model=AlertTestOutcome)
def alert_test_route():
    # Design D2: synchronous per-channel outcomes; unconfigured is a
    # dedicated envelope code and nothing is sent.
    if not alerts.channels_configured():
        raise ApiError(
            400,
            "unconfigured",
            f"no alert channel is configured: set {alerts.SLACK_WEBHOOK_ENV} and/or {alerts.SMTP_HOST_ENV}",
        )
    return to_response(200, alerts.send_test())
