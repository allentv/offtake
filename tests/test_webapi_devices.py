"""add-dev-proxy tasks 2.2/2.3: device-request and device routes (design D1/D5).

Overrides the shared auth bypass so real sessions run (the pattern from
tests/test_webapi_auth.py), isolates the grant store per test, and covers
the create → poll → decide flow: approval binds the session subject,
denial/expiry create nothing, throttle on the unauthenticated create, list
own grants only, self/admin revoke with the RBAC seam, re-approval replacing
a grant, and the device.grant/device.revoke audit events.
"""

from __future__ import annotations

import json
import time
from datetime import datetime

import pytest

from offtake import artifacts, audit, auth, deviceauth, documents, grants
from offtake.webapi import route_request

DEVICE_ID = "dev-abc123"
CLIENT = "10.0.0.7"
_PRIVATE_PEM, PUBLIC_PEM = deviceauth.generate_keypair()
_OTHER_PUBLIC_PEM = deviceauth.generate_keypair()[1]


@pytest.fixture(autouse=True)
def _authenticated_by_default(tmp_path, monkeypatch: pytest.MonkeyPatch, _hermetic_artifacts_root) -> None:
    """Override the shared conftest bypass: real sessions, isolated grants."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))  # store-backed auth state
    monkeypatch.setenv(grants.DEVICES_FILE_ENV, str(tmp_path / "devices.json"))
    grants.reset()


def session_cookie(subject: str) -> str:
    token = auth.create_session(subject, "password")
    return f"{auth.COOKIE_NAME}={token}"


def create_request(
    payload: dict | None = None, client: str = CLIENT
) -> tuple[int, dict]:
    body = json.dumps(
        payload
        if payload is not None
        else {"device_id": DEVICE_ID, "public_key": PUBLIC_PEM, "label": "laptop"}
    ).encode()
    return route_request("POST", "/api/auth/device-requests", body=body, client=client)


def poll(request_id: str) -> tuple[int, dict]:
    return route_request("GET", f"/api/auth/device-requests/{request_id}")


def decide(request_id: str, action: str, cookie: str | None = None) -> tuple[int, dict]:
    return route_request(
        "POST", f"/api/auth/device-requests/{request_id}/{action}", cookie=cookie
    )


def error_code(payload: dict) -> str:
    return payload["error"]["code"]


# --- 2.2: create → poll → approve/deny --------------------------------------


def test_create_poll_approve_binds_the_session_subject() -> None:
    status, created = create_request()
    assert status == 200
    assert set(created) == {"request_id", "approval_url", "device_id", "label", "fingerprint"}
    request_id = created["request_id"]
    assert created["approval_url"] == f"/devices/approve?request_id={request_id}"
    assert created["device_id"] == DEVICE_ID
    assert created["fingerprint"] == deviceauth.fingerprint(PUBLIC_PEM)

    status, pending = poll(request_id)
    assert status == 200
    assert pending["status"] == "pending"
    assert pending["device_id"] == DEVICE_ID
    assert pending["label"] == "laptop"
    assert "subject" not in pending  # not yet bound to anyone

    status, approved = decide(request_id, "approve", session_cookie("alice"))
    assert status == 200
    assert approved == {
        "status": "approved",
        "device_id": DEVICE_ID,
        "label": "laptop",
        "fingerprint": created["fingerprint"],
        "subject": "alice",
    }
    grant = grants.load()[DEVICE_ID]
    assert grant["subject"] == "alice"  # approval binds the session subject
    assert grant["public_key"] == PUBLIC_PEM
    assert grant["label"] == "laptop"
    assert grant["revoked"] is False
    datetime.fromisoformat(grant["created_at"])  # ISO-8601, parses

    status, decided_poll = poll(request_id)
    assert status == 200
    assert decided_poll["status"] == "approved"
    assert decided_poll["subject"] == "alice"
    assert grants.active(DEVICE_ID) is not None  # signature-verifiable now


def test_approve_without_a_session_is_the_standard_401_envelope() -> None:
    _, created = create_request()
    status, payload = decide(created["request_id"], "approve")
    assert (status, payload) == (
        401,
        {"error": {"code": "unauthorized", "message": "not authenticated"}},
    )
    status, payload = decide(created["request_id"], "deny")
    assert status == 401
    assert error_code(payload) == "unauthorized"
    assert grants.load() == {}  # no grant from a session-less attempt


def test_deny_creates_no_grant() -> None:
    _, created = create_request()
    status, payload = decide(created["request_id"], "deny", session_cookie("alice"))
    assert status == 200
    assert payload == {"status": "denied", "device_id": DEVICE_ID}
    assert grants.load() == {}  # denial leaves no grant
    _, polled = poll(created["request_id"])
    assert polled["status"] == "denied"
    assert "subject" not in polled


def test_expired_request_creates_no_grant() -> None:
    _, created = create_request()
    request_id = created["request_id"]
    location = grants._pending_location(request_id)
    assert location is not None
    root, key = location
    stored = documents.get(root, key)
    assert stored is not None
    stored["created_epoch"] = time.time() - (grants.PENDING_TTL_S + 1)
    documents.put(root, key, stored)

    _, polled = poll(request_id)
    assert polled["status"] == "expired"
    status, payload = decide(request_id, "approve", session_cookie("alice"))
    assert status == 409
    assert error_code(payload) == "already_decided"
    assert grants.load() == {}


def test_unknown_request_id_is_404_and_wrong_method_is_405() -> None:
    status, payload = poll("no-such-request")
    assert status == 404
    assert error_code(payload) == "not_found"
    status, payload = decide("no-such-request", "approve", session_cookie("alice"))
    assert status == 404
    assert error_code(payload) == "not_found"
    status, payload = route_request("GET", "/api/auth/device-requests")
    assert status == 405
    assert error_code(payload) == "method_not_allowed"
    status, payload = route_request("POST", "/api/auth/devices")
    assert status == 405
    assert error_code(payload) == "method_not_allowed"


def test_invalid_payloads_are_400() -> None:
    status, payload = create_request({"device_id": "", "public_key": PUBLIC_PEM})
    assert status == 400
    assert error_code(payload) == "invalid_request"
    status, payload = create_request({"device_id": DEVICE_ID, "public_key": "not-a-pem"})
    assert status == 400
    assert error_code(payload) == "invalid_request"
    status, payload = create_request(
        {"device_id": DEVICE_ID, "public_key": PUBLIC_PEM, "label": 7}
    )
    assert status == 400
    assert error_code(payload) == "invalid_request"
    status, payload = route_request("POST", "/api/auth/device-requests", body=b"{nope", client=CLIENT)
    assert status == 400
    assert error_code(payload) == "invalid_request"
    assert grants.load() == {}


def test_repeated_failures_throttle_the_create_like_login() -> None:
    for _ in range(auth.THROTTLE_LIMIT):
        status, _ = create_request({"device_id": "", "public_key": PUBLIC_PEM})
        assert status == 400
    status, payload = create_request(client=CLIENT)  # blocked, even with a valid payload
    assert status == 429
    assert error_code(payload) == "throttled"
    status, _ = create_request(client="192.0.2.9")  # throttle keys per client
    assert status == 200


# --- 2.3: list and revoke ----------------------------------------------------


def grant_for(subject: str, device_id: str, public_key: str = PUBLIC_PEM) -> dict:
    record = {
        "device_id": device_id,
        "public_key": public_key,
        "subject": subject,
        "label": f"{device_id}-label",
        "created_at": "2026-12-31T10:00:00+00:00",
        "revoked": False,
    }
    grants.put(record)
    return record


def test_list_returns_only_the_session_subjects_grants() -> None:
    grant_for("alice", "dev-a")
    grant_for("bob", "dev-b")
    status, payload = route_request("GET", "/api/auth/devices", cookie=session_cookie("alice"))
    assert status == 200
    assert [entry["device_id"] for entry in payload["devices"]] == ["dev-a"]
    assert all(entry["subject"] == "alice" for entry in payload["devices"])


def test_list_requires_a_session() -> None:
    grant_for("alice", "dev-a")
    status, payload = route_request("GET", "/api/auth/devices")
    assert (status, payload) == (
        401,
        {"error": {"code": "unauthorized", "message": "not authenticated"}},
    )


def test_self_revoke_works_and_revoked_grant_stays_listed() -> None:
    grant_for("alice", "dev-a")
    status, payload = route_request(
        "DELETE", "/api/auth/devices/dev-a", cookie=session_cookie("alice")
    )
    assert status == 200
    assert payload == {"device_id": "dev-a", "revoked": True}
    assert grants.active("dev-a") is None  # very next signature would 401
    status, payload = route_request("GET", "/api/auth/devices", cookie=session_cookie("alice"))
    assert status == 200
    assert payload["devices"][0]["revoked"] is True  # still visible, marked revoked
    # idempotent: revoking again still answers 200
    status, payload = route_request(
        "DELETE", "/api/auth/devices/dev-a", cookie=session_cookie("alice")
    )
    assert status == 200
    assert payload["revoked"] is True


def test_admin_revokes_another_subjects_grant() -> None:
    grant_for("bob", "dev-b")
    # conftest seeds bootstrap admin "test"; roles resolve fresh here.
    status, payload = route_request(
        "DELETE", "/api/auth/devices/dev-b", cookie=session_cookie("test")
    )
    assert status == 200
    assert payload == {"device_id": "dev-b", "revoked": True}
    assert grants.active("dev-b") is None


def test_non_admin_revoking_another_subjects_grant_is_403() -> None:
    grant_for("bob", "dev-b")
    status, payload = route_request(
        "DELETE", "/api/auth/devices/dev-b", cookie=session_cookie("alice")
    )
    assert status == 403
    assert error_code(payload) == "forbidden"
    assert grants.active("dev-b") is not None  # denial changes nothing


def test_revoking_an_unknown_device_is_404() -> None:
    status, payload = route_request(
        "DELETE", "/api/auth/devices/dev-404", cookie=session_cookie("alice")
    )
    assert status == 404
    assert error_code(payload) == "not_found"


def test_reapproval_of_an_existing_device_replaces_key_and_clears_revocation() -> None:
    # A revoked grant for this device, signed with the old key...
    grant = {**grant_for("alice", DEVICE_ID, public_key=_OTHER_PUBLIC_PEM), "revoked": True}
    grants.put(grant)
    # ...then the developer logs in again with a fresh keypair.
    _, created = create_request()
    status, _ = decide(created["request_id"], "approve", session_cookie("alice"))
    assert status == 200
    record = grants.load()[DEVICE_ID]
    assert record["public_key"] == PUBLIC_PEM  # new key replaced the old one
    assert record["revoked"] is False  # and access is restored
    assert record["subject"] == "alice"


# --- audit (add-audit-log schema: device.grant / device.revoke only) --------


def test_approve_and_revoke_emit_audit_events_but_deny_does_not() -> None:
    _, created = create_request()
    decide(created["request_id"], "approve", session_cookie("alice"))
    _, other = create_request(
        {"device_id": "dev-xyz", "public_key": _OTHER_PUBLIC_PEM, "label": "yubikey"}
    )
    decide(other["request_id"], "deny", session_cookie("alice"))
    route_request("DELETE", "/api/auth/devices/dev-abc123", cookie=session_cookie("alice"))

    events, _ = audit.query(action="device.grant")
    assert len(events) == 1  # the deny emitted nothing
    grant_event = events[0]
    assert grant_event["actor"] == {"identity": "alice", "type": "human"}
    assert grant_event["target"] == f"device:{DEVICE_ID}"
    assert grant_event["outcome"] == "success"
    assert grant_event["detail"] == {"label": "laptop"}

    events, _ = audit.query(action="device.revoke")
    assert len(events) == 1  # only the first transition, not the idempotent repeat
    assert events[0]["actor"] == {"identity": "alice", "type": "human"}
    assert events[0]["target"] == f"device:{DEVICE_ID}"
    assert events[0]["detail"] == {"label": "laptop", "subject": "alice"}
