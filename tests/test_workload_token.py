"""add-machine-credentials 5.1/5.2: OIDC workload-identity exchange and throttle reuse.

A ``ThreadingHTTPServer`` on ``127.0.0.1:0`` stubs discovery and JWKS for
each test, so every exchange runs through the DEFAULT stdlib-urllib
fetcher against loopback only — no network, no docker, no provider. The
credential store is a real ``CredentialStore`` injected via
``route_request(store=...)``; env config goes through monkeypatch.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from offtake import artifacts, auth, credentials, rbac, webapi, workload
from offtake.webapi import Json, route_request

KID = "workload-stub-1"
PROVIDER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ATTACKER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CLIENT = "10.0.0.9"
OTHER_CLIENT = "10.0.0.10"
FIXED_NOW = 1_700_000_000.0  # store clock for deterministic TTL assertions

_UNSET = object()


def provider_jwks() -> dict[str, Any]:
    jwk = json.loads(RSAAlgorithm.to_jwk(PROVIDER_KEY.public_key()))
    jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
    return {"keys": [jwk]}


def mint(
    issuer: str,
    *,
    sub: str | None = "ci-runner",
    iss: str | None = None,
    aud: str | None = None,
    exp: float | None = None,
    scope: Any = _UNSET,
    key: Any = PROVIDER_KEY,
    kid: str | None = KID,
    alg: str = "RS256",
) -> str:
    """Sign (or craft) a workload token; ``sub=None`` omits the claim entirely."""
    claims: dict[str, Any] = {
        "iss": issuer if iss is None else iss,
        "exp": exp if exp is not None else time.time() + 300,
    }
    if sub is not None:
        claims["sub"] = sub
    if aud is not None:
        claims["aud"] = aud
    if scope is not _UNSET:
        claims["scope"] = scope
    if alg == "none":
        key = None  # PyJWT demands a None key for an unsigned token
    return str(pyjwt.encode(claims, key, algorithm=alg, headers={"kid": kid} if kid else None))


class StubProvider:
    """Loopback discovery + JWKS server backing one test."""

    def __init__(self, issuer: str) -> None:
        self.issuer = issuer

    def mint(self, **kwargs: Any) -> str:
        return mint(self.issuer, **kwargs)


@pytest.fixture()
def provider() -> Iterator[StubProvider]:
    base: dict[str, str] = {"issuer": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/.well-known/openid-configuration":
                payload: dict[str, Any] = {
                    "issuer": base["issuer"],
                    "jwks_uri": f"{base['issuer']}/jwks",
                }
            elif self.path == "/jwks":
                payload = provider_jwks()
            else:
                self.send_error(404)
                return
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass  # keep pytest output clean

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base["issuer"] = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield StubProvider(base["issuer"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the shared conftest bypass: real guard, fresh store-backed
    auth state — one isolated store root per test (add-ha D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Empty role store per test — no bootstrap, no leftover assignments."""
    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.delenv(rbac.BOOTSTRAP_ADMINS_ENV, raising=False)
    rbac.load()
    rbac._SINKS.clear()


@pytest.fixture(autouse=True)
def _workload_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts unconfigured and enables exactly what it needs."""
    for name in (
        workload.ISSUER_ENV,
        workload.AUDIENCE_ENV,
        workload.SCOPES_ENV,
        workload.SCOPE_CLAIM_ENV,
        workload.TTL_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_store_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every exchange below injects ``store=``; never build the process singleton."""
    monkeypatch.setattr(webapi.auth, "_credential_store_instance", None)


@pytest.fixture()
def store(tmp_path) -> credentials.CredentialStore:
    return credentials.CredentialStore(tmp_path / "credentials.json")


def post_workload(body: bytes, *, store, client: str = CLIENT, **kwargs: Any) -> tuple[int, Json]:
    return route_request(
        "POST", "/api/auth/workload-token", body=body, client=client, store=store, **kwargs
    )


def exchange(token: str, *, store, client: str = CLIENT, **kwargs: Any) -> tuple[int, Json]:
    return post_workload(json.dumps({"token": token}).encode(), store=store, client=client, **kwargs)


def assert_unauthorized(status: int, payload: Json) -> None:
    assert (status, payload["error"]["code"]) == (401, "unauthorized")
    assert set(payload["error"]) == {"code", "message"}  # uniform envelope


# --- 5.1: configuration and the happy path -----------------------------------


def test_exchange_is_401_when_no_issuer_is_configured(store) -> None:
    status, payload = exchange(mint("https://idp.example.test"), store=store)

    assert_unauthorized(status, payload)
    assert store.list() == []


def test_valid_workload_token_mints_a_usable_credential(provider, monkeypatch, jobs_file, store) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)

    status, payload = exchange(provider.mint(sub="ci-runner"), store=store)

    assert status == 200
    assert set(payload) == {"credential", "token"}
    credential = payload["credential"]
    assert credential["name"] == "oidc:ci-runner"
    assert credential["subject"] == "ci-runner"
    assert set(credential["scopes"]) == {"ci:run", "artifacts:read"}
    assert credential["expires_at"] is not None
    assert "token" not in json.dumps(store.list())  # revealed once, never listed

    # usable on the API like a static credential (subject's role seeded first)
    rbac.set_role("ci-runner", "developer")
    headers = {"Authorization": f"Bearer {payload['token']}"}
    status, jobs = route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)
    assert status == 200
    assert [job["name"] for job in jobs["jobs"]]


def test_issuer_only_configuration_accepts_any_audience(provider, monkeypatch, store) -> None:
    """No provider-specific config beyond the issuer URL (D6/spec)."""
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)

    status, payload = exchange(provider.mint(aud="api://some-audience"), store=store)

    assert status == 200
    assert set(payload["credential"]["scopes"]) == {"ci:run", "artifacts:read"}


# --- 5.1: scope mapping ------------------------------------------------------


def test_scope_claim_narrows_the_allowed_set(provider, monkeypatch, store) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)
    monkeypatch.setenv(workload.SCOPE_CLAIM_ENV, "scope")

    status, payload = exchange(provider.mint(scope="artifacts:read"), store=store)
    assert status == 200
    assert payload["credential"]["scopes"] == ["artifacts:read"]  # claim ∩ allowed

    _, payload = exchange(provider.mint(scope="artifacts:read roles"), store=store)
    assert payload["credential"]["scopes"] == ["artifacts:read"]  # out-of-set value dropped

    _, payload = exchange(provider.mint(), store=store)  # claim absent → full allowed set
    assert set(payload["credential"]["scopes"]) == {"ci:run", "artifacts:read"}

    status, payload = exchange(provider.mint(scope=""), store=store)
    assert status == 200  # empty result still creates the credential (fail closed)
    assert payload["credential"]["scopes"] == []


def test_allowed_scopes_always_intersect_the_registry_vocabulary(provider, monkeypatch, store) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)
    monkeypatch.setenv(workload.SCOPES_ENV, "ci:run,not-a-scope")

    status, payload = exchange(provider.mint(), store=store)

    assert status == 200
    assert payload["credential"]["scopes"] == ["ci:run"]  # unknown name drops silently


# --- 5.1: every rejected presentation ----------------------------------------


@pytest.mark.parametrize(
    "case",
    ["wrong_audience", "wrong_issuer", "bad_signature", "expired", "missing_sub", "alg_none", "hs256"],
)
def test_invalid_tokens_are_401_and_create_nothing(provider, monkeypatch, store, case: str) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)
    if case == "wrong_audience":
        monkeypatch.setenv(workload.AUDIENCE_ENV, "api://expected")
        token = provider.mint(aud="api://elsewhere")
    elif case == "wrong_issuer":
        token = provider.mint(iss="https://other-issuer.test")
    elif case == "bad_signature":
        token = provider.mint(key=ATTACKER_KEY)  # kid matches the published key
    elif case == "expired":
        token = provider.mint(exp=time.time() - 3600)
    elif case == "missing_sub":
        token = provider.mint(sub=None)
    elif case == "alg_none":
        token = provider.mint(alg="none")
    else:
        token = provider.mint(key="shared-secret-0123456789abcdef0123456789abcdef", alg="HS256")

    status, payload = exchange(token, store=store)

    assert_unauthorized(status, payload)
    assert store.list() == []  # no credential is created on a rejected exchange


def test_discovery_failure_is_401_with_no_credential(provider, monkeypatch, store) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)

    def unreachable(url: str) -> dict[str, Any]:
        raise urllib.error.URLError(f"cannot reach {url}")

    status, payload = exchange(provider.mint(), store=store, workload_fetcher=unreachable)

    assert_unauthorized(status, payload)
    assert store.list() == []


# --- 5.1: revocation and TTL -------------------------------------------------


def test_exchanged_credential_revokes_like_a_static_one(provider, monkeypatch, jobs_file, store) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)
    status, payload = exchange(provider.mint(), store=store)
    assert status == 200
    rbac.set_role("ci-runner", "developer")
    headers = {"Authorization": f"Bearer {payload['token']}"}
    assert route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)[0] == 200

    store.revoke(payload["credential"]["id"])

    status, body = route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)
    assert (status, body["error"]["code"]) == (401, "unauthorized")


def test_ttl_defaults_to_24h_and_honors_the_env_override(provider, monkeypatch, tmp_path) -> None:
    fixed_store = credentials.CredentialStore(tmp_path / "credentials.json", clock=lambda: FIXED_NOW)
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)
    expected: set[float] = set()

    exchange(provider.mint(), store=fixed_store)  # default 24h
    expected.add(FIXED_NOW + 24 * 3600)

    monkeypatch.setenv(workload.TTL_ENV, "1h")
    exchange(provider.mint(), store=fixed_store)
    expected.add(FIXED_NOW + 3600)

    monkeypatch.setenv(workload.TTL_ENV, "banana")  # invalid → warning + default
    exchange(provider.mint(), store=fixed_store)
    expected.add(FIXED_NOW + 24 * 3600)

    entries = fixed_store.list()
    assert len(entries) == 3
    assert {entry["expires_at"] for entry in entries} == expected


# --- 5.2: the failed-attempt throttle ----------------------------------------


def test_repeated_invalid_presentations_throttle_the_client(provider, monkeypatch, store) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)

    for index in range(auth.THROTTLE_LIMIT):
        status, payload = exchange(provider.mint(key=ATTACKER_KEY, sub=f"attacker-{index}"), store=store)
        assert (status, payload["error"]["code"]) == (401, "unauthorized")

    # blocked regardless of payload: even a valid token for this client 429s
    status, payload = exchange(provider.mint(sub="ci-runner"), store=store)
    assert (status, payload["error"]["code"]) == (429, "throttled")
    assert set(payload["error"]) == {"code", "message"}
    assert store.list() == []

    # a different client key is not blocked (the key includes the client)
    status, payload = exchange(provider.mint(sub="ci-runner"), store=store, client=OTHER_CLIENT)
    assert status == 200


def test_malformed_bodies_are_400_and_never_count_toward_the_throttle(
    provider, monkeypatch, store
) -> None:
    monkeypatch.setenv(workload.ISSUER_ENV, provider.issuer)

    for body in (b"{not json", b"{}", b'{"token": ""}', b'{"token": 42}', b'{"token": null}'):
        status, payload = post_workload(body, store=store)
        assert (status, payload["error"]["code"]) == (400, "invalid_request")

    # none of those counted: one bad presentation is still a plain 401, not a 429
    status, payload = exchange(provider.mint(key=ATTACKER_KEY), store=store)
    assert (status, payload["error"]["code"]) == (401, "unauthorized")
