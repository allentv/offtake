"""Device signature scheme (add-dev-proxy D2): round trips and rejection paths."""

from __future__ import annotations

import time

import jwt
import pytest

from offtake import deviceauth

METHOD = "GET"
TARGET = "/api/jobs?limit=10"
BODY = b'{"select": "tag:daily"}'


@pytest.fixture()
def keypair() -> tuple[str, str]:
    return deviceauth.generate_keypair()


def test_round_trip_returns_the_signing_device_id(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    assert headers[deviceauth.DEVICE_ID_HEADER] == "dev-1"
    assert (
        deviceauth.verify_request(headers, METHOD, TARGET, BODY, public_pem) == "dev-1"
    )


def test_claims_are_exactly_the_documented_set(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    claims = jwt.decode(
        headers[deviceauth.DEVICE_AUTH_HEADER], public_pem, algorithms=[deviceauth.SIGNATURE_ALGORITHM]
    )
    assert set(claims) == {"device_id", "method", "path", "body_sha256", "ts"}
    assert claims["path"] == TARGET
    assert claims["method"] == METHOD
    assert claims["body_sha256"] == deviceauth.body_digest(BODY)


def test_missing_body_hashes_as_empty(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request("GET", "/api/health", None, "dev-1", private_pem)
    assert deviceauth.verify_request(headers, "GET", "/api/health", None, public_pem) == "dev-1"
    # An empty body and no body are the same claim, nothing else is.
    assert deviceauth.body_digest(None) == deviceauth.body_digest(b"")


def test_tampered_body_is_rejected(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    with pytest.raises(deviceauth.DeviceAuthError, match="body"):
        deviceauth.verify_request(headers, METHOD, TARGET, BODY + b" ", public_pem)


def test_tampered_path_is_rejected(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    with pytest.raises(deviceauth.DeviceAuthError, match="path"):
        deviceauth.verify_request(headers, METHOD, "/api/jobs?limit=1", BODY, public_pem)


def test_tampered_method_is_rejected(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    with pytest.raises(deviceauth.DeviceAuthError, match="method"):
        deviceauth.verify_request(headers, "POST", TARGET, BODY, public_pem)


def test_signature_from_an_unknown_key_is_rejected(keypair: tuple[str, str]) -> None:
    private_pem, _ = keypair
    _, other_public_pem = deviceauth.generate_keypair()
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    with pytest.raises(deviceauth.DeviceAuthError, match="invalid device signature"):
        deviceauth.verify_request(headers, METHOD, TARGET, BODY, other_public_pem)


def test_timestamp_outside_the_window_is_rejected(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    signed_at = float(
        jwt.decode(
            headers[deviceauth.DEVICE_AUTH_HEADER],
            public_pem,
            algorithms=[deviceauth.SIGNATURE_ALGORITHM],
        )["ts"]
    )
    for skew in (-deviceauth.SIGNATURE_WINDOW_S - 1, deviceauth.SIGNATURE_WINDOW_S + 1):
        with pytest.raises(deviceauth.DeviceAuthError, match="window"):
            deviceauth.verify_request(headers, METHOD, TARGET, BODY, public_pem, now=signed_at + skew)
    # Inside the window, including the exact boundary, verifies.
    deviceauth.verify_request(
        headers, METHOD, TARGET, BODY, public_pem, now=signed_at + deviceauth.SIGNATURE_WINDOW_S
    )


def test_fresh_timestamp_verifies_against_the_clock(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    assert deviceauth.verify_request(headers, METHOD, TARGET, BODY, public_pem)  # real clock


def test_missing_headers_are_rejected(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    with pytest.raises(deviceauth.DeviceAuthError, match="Device-Id header"):
        deviceauth.verify_request(
            {deviceauth.DEVICE_AUTH_HEADER: headers[deviceauth.DEVICE_AUTH_HEADER]},
            METHOD,
            TARGET,
            BODY,
            public_pem,
        )
    with pytest.raises(deviceauth.DeviceAuthError, match="Device-Auth header"):
        deviceauth.verify_request(
            {deviceauth.DEVICE_ID_HEADER: "dev-1"}, METHOD, TARGET, BODY, public_pem
        )


def test_header_lookup_is_case_insensitive(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", private_pem)
    lower = {key.lower(): value for key, value in headers.items()}
    assert deviceauth.verify_request(lower, METHOD, TARGET, BODY, public_pem) == "dev-1"


def test_fingerprint_is_stable_and_key_specific(keypair: tuple[str, str]) -> None:
    _, public_pem = keypair
    other_private_pem, other_public_pem = deviceauth.generate_keypair()
    assert deviceauth.fingerprint(public_pem) == deviceauth.fingerprint(public_pem)
    assert deviceauth.fingerprint(public_pem) != deviceauth.fingerprint(other_public_pem)
    assert len(deviceauth.fingerprint(public_pem)) == 64
    assert set(deviceauth.fingerprint(public_pem)) <= set("0123456789abcdef")
    # The fingerprint is derived from the same key the signature verifies with.
    headers = deviceauth.sign_request(METHOD, TARGET, BODY, "dev-1", other_private_pem)
    assert deviceauth.verify_request(headers, METHOD, TARGET, BODY, other_public_pem) == "dev-1"


def test_canonical_path_covers_query_and_raw_fallbacks() -> None:
    assert deviceauth.canonical_path("http://host:8080/api/x?y=1") == "/api/x?y=1"
    assert deviceauth.canonical_path("/api/x") == "/api/x"
    assert deviceauth.canonical_path("/api/x?a=b#c") == "/api/x?a=b"  # fragment never signed
    assert deviceauth.canonical_path("unix://%2Ftmp%2Fsock/api/x?q") == "/api/x?q"
    assert deviceauth.canonical_path("://broken") == "://broken"  # urlsplit ValueError fallback


def test_keypair_is_loadable_pem(keypair: tuple[str, str]) -> None:
    private_pem, public_pem = keypair
    assert "BEGIN PRIVATE KEY" in private_pem
    assert "BEGIN PUBLIC KEY" in public_pem
    assert deviceauth.fingerprint(public_pem)


def test_dev_state_dir_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(deviceauth.DEV_STATE_DIR_ENV, raising=False)
    assert str(deviceauth.dev_state_dir()).endswith("offtake/dev")
    monkeypatch.setenv(deviceauth.DEV_STATE_DIR_ENV, "/tmp/custom-dev")
    assert deviceauth.dev_state_dir() == __import__("pathlib").Path("/tmp/custom-dev")


def test_sign_uses_the_current_clock() -> None:
    private_pem, public_pem = deviceauth.generate_keypair()
    headers = deviceauth.sign_request("GET", "/api/health", None, "d", private_pem)
    claims_ts = __import__("jwt").decode(
        headers[deviceauth.DEVICE_AUTH_HEADER], public_pem, algorithms=[deviceauth.SIGNATURE_ALGORITHM]
    )["ts"]
    assert abs(time.time() - claims_ts) <= deviceauth.SIGNATURE_WINDOW_S
