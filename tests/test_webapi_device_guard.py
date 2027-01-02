"""add-dev-proxy tasks 3.1 (server envelope negatives) and 3.2: the guard.

Grants are created directly; requests are signed with deviceauth exactly as
the CLI does. Covers the 401 envelope for tampered body/path, an ungranted
key, a stale timestamp, missing headers, and unknown/revoked grants — plus
the two promises of the seam: a role change lands on the very next signed
request without re-login, and a present-but-invalid signature never falls
back to a session cookie.
"""

from __future__ import annotations

import time

import jwt
import pytest

from offtake import artifacts, auth, deviceauth, grants, rbac
from offtake.webapi import route_request

DEVICE_ID = "dev-guard-1"
_SUBJECT = "dev-user"
_PRIVATE_PEM, PUBLIC_PEM = deviceauth.generate_keypair()
_OTHER_PRIVATE_PEM = deviceauth.generate_keypair()[0]  # (private, public)


@pytest.fixture(autouse=True)
def _authenticated_by_default(tmp_path, monkeypatch: pytest.MonkeyPatch, _hermetic_artifacts_root) -> None:
    """Override the shared conftest bypass: the real guard runs, no fake session."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))  # store-backed auth state
    monkeypatch.setenv(grants.DEVICES_FILE_ENV, str(tmp_path / "devices.json"))
    grants.reset()


def put_grant(subject: str = _SUBJECT, public_key: str = PUBLIC_PEM, device_id: str = DEVICE_ID) -> None:
    grants.put(
        {
            "device_id": device_id,
            "public_key": public_key,
            "subject": subject,
            "label": "laptop",
            "created_at": "2026-12-31T10:00:00+00:00",
            "revoked": False,
        }
    )


def sign(
    method: str,
    target: str,
    body: bytes | None = None,
    device_id: str = DEVICE_ID,
    private_key: str = _PRIVATE_PEM,
) -> dict[str, str]:
    return deviceauth.sign_request(method, target, body, device_id, private_key)


def assert_401(payload: dict, message_part: str | None = None) -> None:
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message"}
    assert payload["error"]["code"] == "unauthorized"
    if message_part is not None:
        assert message_part in payload["error"]["message"]


# --- 3.1: signed requests pass; every forgery lands in the 401 envelope ------


def test_valid_signature_serves_the_route_as_the_grant_subject(jobs_file) -> None:
    put_grant()
    rbac.set_role(_SUBJECT, "developer")
    status, payload = route_request(
        "GET", "/api/jobs", headers=sign("GET", "/api/jobs"), jobs_file=jobs_file
    )
    assert status == 200
    assert {job["name"] for job in payload["jobs"]} == {"nightly", "on-demand", "ship"}


def test_identity_reaches_the_permission_check(jobs_file) -> None:
    put_grant()  # subject with no role at all
    status, payload = route_request(
        "GET", "/api/jobs", headers=sign("GET", "/api/jobs"), jobs_file=jobs_file
    )
    assert status == 403
    assert payload["error"]["code"] == "forbidden"
    assert _SUBJECT in payload["error"]["message"]  # the grant's identity, not anonymous


def test_tampered_body_is_401(jobs_file) -> None:
    put_grant()
    rbac.set_role(_SUBJECT, "admin")
    headers = sign("POST", "/api/alerts/test", b"{}")
    status, payload = route_request(
        "POST", "/api/alerts/test", headers=headers, body=b'{"tampered":true}', jobs_file=jobs_file
    )
    assert status == 401
    assert_401(payload, "request body")


def test_tampered_path_is_401(jobs_file) -> None:
    put_grant()
    status, payload = route_request(
        "GET", "/api/freshness", headers=sign("GET", "/api/jobs"), jobs_file=jobs_file
    )
    assert status == 401
    assert_401(payload, "request path")


def test_signature_from_a_key_the_grant_does_not_hold_is_401(jobs_file) -> None:
    put_grant()  # grant holds PUBLIC_PEM; signed with a different keypair
    headers = sign("GET", "/api/jobs", private_key=_OTHER_PRIVATE_PEM)
    status, payload = route_request("GET", "/api/jobs", headers=headers, jobs_file=jobs_file)
    assert status == 401
    assert_401(payload, "invalid device signature")


def test_stale_timestamp_is_401(jobs_file) -> None:
    put_grant()
    claims = {
        "device_id": DEVICE_ID,
        "method": "GET",
        "path": "/api/jobs",
        "body_sha256": deviceauth.body_digest(None),
        "ts": int(time.time()) - 3600,  # replay far outside the ±30 s window
    }
    headers = {
        deviceauth.DEVICE_ID_HEADER: DEVICE_ID,
        deviceauth.DEVICE_AUTH_HEADER: jwt.encode(claims, _PRIVATE_PEM, algorithm="RS256"),
    }
    status, payload = route_request("GET", "/api/jobs", headers=headers, jobs_file=jobs_file)
    assert status == 401
    assert_401(payload, "outside the accepted window")


def test_missing_device_headers_on_a_guarded_route_are_401(jobs_file) -> None:
    put_grant()
    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file)
    assert status == 401
    assert_401(payload, "authentication required")


def test_auth_header_without_the_device_id_header_is_401(jobs_file) -> None:
    put_grant()
    headers = sign("GET", "/api/jobs")
    headers.pop(deviceauth.DEVICE_ID_HEADER)
    status, payload = route_request("GET", "/api/jobs", headers=headers, jobs_file=jobs_file)
    assert status == 401
    assert_401(payload, deviceauth.DEVICE_ID_HEADER)


def test_revoked_grant_401s_on_the_very_next_request(jobs_file) -> None:
    put_grant()
    rbac.set_role(_SUBJECT, "developer")
    status, _ = route_request(
        "GET", "/api/jobs", headers=sign("GET", "/api/jobs"), jobs_file=jobs_file
    )
    assert status == 200
    grants.revoke(DEVICE_ID)
    status, payload = route_request(
        "GET", "/api/jobs", headers=sign("GET", "/api/jobs"), jobs_file=jobs_file
    )
    assert status == 401
    assert_401(payload, "unknown or revoked")


def test_unknown_grant_is_401(jobs_file) -> None:
    status, payload = route_request(
        "GET", "/api/jobs", headers=sign("GET", "/api/jobs"), jobs_file=jobs_file
    )
    assert status == 401
    assert_401(payload, "unknown or revoked")


# --- 3.2: roles resolve fresh per request; no session fallback ---------------


def test_role_change_applies_to_the_next_signed_request_without_relogin() -> None:
    put_grant()
    rbac.set_role(_SUBJECT, "developer")
    status, payload = route_request("GET", "/api/roles", headers=sign("GET", "/api/roles"))
    assert status == 403
    assert payload["error"]["code"] == "forbidden"

    rbac.set_role(_SUBJECT, "admin")  # while the "proxy" keeps running, no re-login
    status, payload = route_request("GET", "/api/roles", headers=sign("GET", "/api/roles"))
    assert status == 200
    assert {"subject": _SUBJECT, "role": "admin"} in payload["roles"]


def test_invalid_signature_never_falls_back_to_the_session_cookie(
    monkeypatch: pytest.MonkeyPatch, jobs_file
) -> None:
    put_grant()
    monkeypatch.setattr(
        auth, "session_from_cookie", lambda cookie: {"subject": "alice", "method": "password"}
    )
    headers = sign("GET", "/api/jobs", private_key=_OTHER_PRIVATE_PEM)
    status, payload = route_request(
        "GET", "/api/jobs", headers=headers, cookie="offtake_session=live", jobs_file=jobs_file
    )
    assert status == 401  # the live session did not rescue the bad signature
    assert_401(payload, "invalid device signature")


def test_unknown_device_with_a_live_session_still_401s(
    monkeypatch: pytest.MonkeyPatch, jobs_file
) -> None:
    monkeypatch.setattr(
        auth, "session_from_cookie", lambda cookie: {"subject": "alice", "method": "password"}
    )
    status, payload = route_request(
        "GET",
        "/api/jobs",
        headers=sign("GET", "/api/jobs"),
        cookie="offtake_session=live",
        jobs_file=jobs_file,
    )
    assert status == 401
    assert_401(payload, "unknown or revoked")

