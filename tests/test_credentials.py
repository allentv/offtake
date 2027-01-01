"""add-machine-credentials 1.1/1.2: credential store and scope registry (D2/D4).

Store tests cover issue→validate, hash-only storage, immediate revocation,
rotation, expiry via an injected clock, and cross-process (mtime) reload;
registry tests pin the initial route→scope mapping and assert that every
route in ``webapi._route`` is either exempt or mapped, so a new route
without a registry entry fails loudly (D4's fail-closed rule).
"""

from __future__ import annotations

import hashlib
import json
import os

import pytest

from offtake import webapi
from offtake.credentials import (
    SCOPE_NAMES,
    STORE_ENV,
    CredentialStore,
    UnknownCredential,
    UnknownScope,
    acceptable_scopes,
    default_store,
    default_store_path,
)


class FakeClock:
    """Deterministic stand-in for ``time.time`` — no sleeps anywhere."""

    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def store(tmp_path, clock) -> CredentialStore:
    return CredentialStore(tmp_path / "credentials.json", clock=clock)


# --- 1.1: issue / validate round trip ---------------------------------------


def test_issue_validate_round_trip(store: CredentialStore, clock: FakeClock) -> None:
    created, token = store.issue("ci", ["ci:run"])
    assert created["name"] == "ci"
    assert created["subject"] == "ci"  # defaults to the name
    assert created["scopes"] == ["ci:run"]
    assert "token_hash" not in created
    assert created["created_at"] == clock()

    clock.advance(5)
    entry = store.validate(token)
    assert entry is not None
    assert entry["id"] == created["id"]
    assert entry["subject"] == "ci"
    assert entry["scopes"] == ["ci:run"]
    assert entry["created_at"] == clock() - 5
    assert entry["last_used_at"] == clock()  # refreshed on every successful validation
    assert "token_hash" not in entry


def test_issue_honors_an_explicit_subject(store: CredentialStore) -> None:
    created, _ = store.issue("ci", ["ci:run"], subject="ci-bot")
    assert created["subject"] == "ci-bot"


def test_storage_holds_only_the_hash(tmp_path, clock) -> None:
    path = tmp_path / "credentials.json"
    store = CredentialStore(path, clock=clock)
    created, token = store.issue("ci", ["ci:run"])
    _, _, secret = token.split("_", 2)

    on_disk = path.read_text()
    assert token not in on_disk
    assert secret not in on_disk

    raw = json.loads(on_disk)
    assert raw[created["id"]]["token_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert raw[created["id"]]["token_hash"] not in token  # hash is not the secret


def test_malformed_tokens_validate_as_invalid(store: CredentialStore) -> None:
    _, token = store.issue("ci", ["ci:run"])
    cid = store.list()[0]["id"]
    good_secret = token.split("_", 2)[2]
    for bad in (
        "",
        "garbage",
        "otk_noseparator",
        f"bad_{cid}_{good_secret}",  # wrong prefix
        f"otk_unknownid_{good_secret}",  # unknown id
        f"otk_{cid}_",  # empty secret
        f"otk_{cid}_{good_secret}x",  # hash mismatch
    ):
        assert store.validate(bad) is None, bad


# --- 1.1: revocation and rotation -------------------------------------------


def test_revoke_invalidates_immediately(store: CredentialStore, clock: FakeClock) -> None:
    _, token = store.issue("ci", ["ci:run"])
    cid = store.list()[0]["id"]
    assert store.validate(token) is not None

    revoked = store.revoke(cid)
    assert revoked["revoked_at"] == clock()
    assert store.validate(token) is None  # same process, no restart
    assert store.list()[0]["revoked_at"] == clock()

    store.revoke(cid)  # second revoke keeps the original timestamp
    assert store.list()[0]["revoked_at"] == clock()


def test_rotate_keeps_identity_and_swaps_the_secret(store: CredentialStore, clock: FakeClock) -> None:
    _, old_token = store.issue("ci", ["ci:run"], subject="ci-bot")
    created = store.list()[0]

    rotated, new_token = store.rotate(created["id"])
    assert new_token != old_token
    for field in ("id", "name", "subject", "scopes", "created_at"):
        assert rotated[field] == created[field], field

    assert store.validate(new_token) is not None
    assert store.validate(old_token) is None  # old secret no longer matches the hash


# --- 1.1: expiry, unknown ids/scopes, list hygiene --------------------------


def test_expired_credentials_validate_as_invalid(store: CredentialStore, clock: FakeClock) -> None:
    _, token = store.issue("ci", ["ci:run"], expires_at=clock() + 10)
    assert store.validate(token) is not None

    clock.advance(10)  # boundary: expires_at <= now counts as expired
    assert store.validate(token) is None

    _, open_ended = store.issue("ci", ["ci:run"])  # no expiry never expires
    clock.advance(10_000_000)
    assert store.validate(open_ended) is not None


def test_unknown_ids_and_scopes_raise(store: CredentialStore) -> None:
    with pytest.raises(UnknownCredential):
        store.revoke("nosuchid")
    with pytest.raises(UnknownCredential):
        store.rotate("nosuchid")
    with pytest.raises(UnknownScope):
        store.issue("root", ["admin"])
    with pytest.raises(UnknownScope):
        store.issue("ci", ["ci:run", "not-a-scope"])
    assert store.list() == []  # rejected before any write


def test_list_returns_metadata_only(store: CredentialStore) -> None:
    _, token = store.issue("ci", ["ci:run"])
    _, _, secret = token.split("_", 2)

    listed = store.list()
    assert len(listed) == 1
    assert "token_hash" not in listed[0]
    serialized = json.dumps(listed)
    assert token not in serialized
    assert secret not in serialized


# --- 1.1: cross-process reload ----------------------------------------------


def test_mtime_reload_sees_writes_from_another_store(tmp_path, clock) -> None:
    path = tmp_path / "credentials.json"
    reader = CredentialStore(path, clock=clock)
    assert reader.list() == []  # warms the cache on the absent file

    writer = CredentialStore(path, clock=clock)
    _, first = writer.issue("seed", ["ci:run"])
    assert reader.validate(first) is not None  # file appeared: re-read, never told

    _, second = writer.issue("ci", ["artifacts:read"])
    bumped = path.stat().st_mtime_ns + 1_000_000_000  # stand-in for the CLI's later write
    os.utime(path, ns=(bumped, bumped))
    assert reader.validate(second) is not None  # mtime moved: re-read, never told
    assert reader.validate(first) is not None  # seed entry survives the reload


# --- store path wiring -------------------------------------------------------


def test_default_store_path_follows_the_documented_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.delenv(STORE_ENV, raising=False)
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(tmp_path))
    assert default_store_path() == tmp_path / ".offtake" / "credentials.json"

    monkeypatch.setenv(STORE_ENV, str(tmp_path / "custom.json"))
    assert default_store_path() == tmp_path / "custom.json"
    assert default_store().path == tmp_path / "custom.json"


# --- 1.2: scope registry -----------------------------------------------------

_READ_SAMPLE_PATHS = (
    "/api/jobs",
    "/api/freshness",
    "/api/lineage",
    "/api/catalog",
    "/api/runs",
    "/api/runs/abc",
    "/api/runs/abc/results",
    "/api/runs/abc/blast-radius",
    "/api/runs/abc/artifacts/manifest.json",
    "/api/ci/runs/abc",
    "/api/ci/topology",
    "/api/artifacts/proj/prod/manifest.json",
)

_SESSION_ONLY_SAMPLES = (
    ("GET", "/api/environments"),
    ("GET", "/api/alerts/channels"),
    ("POST", "/api/alerts/test"),
    ("GET", "/api/roles"),
    ("PUT", "/api/roles/sam"),
    ("DELETE", "/api/roles/sam"),
    ("GET", "/api/audit"),  # add-audit-log: admin-class, session-only
    ("GET", "/api/credentials"),
    ("POST", "/api/credentials"),
    ("POST", "/api/credentials/abc/revoke"),
    ("POST", "/api/credentials/abc/rotate"),
)

_TRIGGER_SAMPLES = (
    ("POST", "/api/jobs/etl/run"),
    ("POST", "/api/runs/abc/rerun"),
    ("POST", "/api/ci/runs"),
    ("POST", "/api/develop/preview"),  # add-develop-preview: run-dev trigger family
)

# The artifact-write route (add-ci-runner-topology task 2.5): the one and
# only route artifacts:write may ever open.
_ARTIFACT_WRITE_SAMPLE = ("POST", "/api/artifacts/proj/prod/manifest.json")


def test_read_routes_accept_either_read_scope() -> None:
    expected = frozenset({"artifacts:read", "agent:read"})
    for path in _READ_SAMPLE_PATHS:
        assert acceptable_scopes("GET", path) == expected, path


def test_trigger_routes_accept_either_trigger_scope() -> None:
    expected = frozenset({"ci:run", "agent:write"})
    for method, path in _TRIGGER_SAMPLES:
        assert acceptable_scopes(method, path) == expected, (method, path)


def test_session_only_routes_map_to_no_credential_scope() -> None:
    for method, path in _SESSION_ONLY_SAMPLES:
        assert acceptable_scopes(method, path) == frozenset(), (method, path)


def test_unmapped_and_exempt_paths_read_as_none() -> None:
    assert acceptable_scopes("GET", "/api/not-a-route") is None  # fail closed
    assert acceptable_scopes("POST", "/api/jobs") is None  # method mismatch on a mapped family
    for path in ("/api/health", "/api/version", "/api/auth/session", "/api/auth/login"):
        assert acceptable_scopes("GET", path) is None  # exempt: never consulted by the guard


def test_reserved_write_scope_maps_only_to_the_artifact_write_route(tmp_path, clock) -> None:
    store = CredentialStore(tmp_path / "credentials.json", clock=clock)
    created, token = store.issue("ci", ["artifacts:write"])
    assert created["scopes"] == ["artifacts:write"]
    assert store.validate(token) is not None
    assert "artifacts:write" in SCOPE_NAMES
    assert acceptable_scopes(*_ARTIFACT_WRITE_SAMPLE) == frozenset({"artifacts:write"})
    for method, path in _ROUTE_SAMPLES:
        if (method, path) == _ARTIFACT_WRITE_SAMPLE:
            continue
        scopes = acceptable_scopes(method, path)
        assert scopes is None or "artifacts:write" not in scopes, (method, path)


# --- 1.2: every route in webapi._route is exempt or mapped -------------------

_ROUTE_SAMPLES = [
    # exempt: health, version pin, contract document, auth namespace
    ("GET", "/api/health"),
    ("GET", "/api/version"),
    ("GET", "/api/openapi.json"),
    ("GET", "/api/docs"),
    ("GET", "/api/auth/session"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/methods"),
    ("GET", "/api/auth/oidc/start"),
    ("GET", "/api/auth/oidc/callback"),
    ("POST", "/api/auth/device-requests"),
    ("GET", "/api/auth/device-requests/abc"),
    ("POST", "/api/auth/device-requests/abc/approve"),
    ("POST", "/api/auth/device-requests/abc/deny"),
    ("GET", "/api/auth/devices"),
    ("DELETE", "/api/auth/devices/abc"),
    ("POST", "/api/auth/workload-token"),
    # read routes
    ("GET", "/api/jobs"),
    ("POST", "/api/jobs/validate"),  # add-job-scaffold: side-effect-free validate
    ("GET", "/api/jobs/templates"),  # add-job-scaffold: scaffold presets
    ("GET", "/api/freshness"),
    ("GET", "/api/lineage"),
    ("GET", "/api/catalog"),
    ("GET", "/api/runs"),
    ("GET", "/api/runs/abc"),
    ("GET", "/api/runs/abc/results"),
    ("GET", "/api/runs/abc/blast-radius"),
    ("GET", "/api/runs/abc/artifacts/manifest.json"),
    # trigger routes
    ("POST", "/api/jobs/etl/run"),
    ("POST", "/api/runs/abc/rerun"),
    # session-only protected routes
    ("GET", "/api/environments"),
    ("GET", "/api/alerts/channels"),
    ("POST", "/api/alerts/test"),
    ("GET", "/api/roles"),
    ("PUT", "/api/roles/sam"),
    ("DELETE", "/api/roles/sam"),
    ("GET", "/api/audit"),  # add-audit-log: admin-class trail read
    ("GET", "/api/apply-requests"),  # add-prod-apply-approval: session-only governance
    ("POST", "/api/apply-requests/run1/approve"),
    ("POST", "/api/apply-requests/run1/reject"),
    # credential admin routes (add-machine-credentials task 4.1)
    ("GET", "/api/credentials"),
    ("POST", "/api/credentials"),
    ("POST", "/api/credentials/abc/revoke"),
    ("POST", "/api/credentials/abc/rotate"),
    # CI run + artifact transport routes (add-ci-runner-topology task 2.5)
    ("POST", "/api/ci/runs"),
    ("GET", "/api/ci/runs/abc"),
    ("GET", "/api/ci/topology"),
    ("GET", "/api/artifacts/proj/prod/manifest.json"),
    ("POST", "/api/artifacts/proj/prod/manifest.json"),
    # CI event ingress (add-ci-event-ingress): HMAC-signed delivery, exempt
    ("POST", "/api/events"),
    # develop loop (add-develop-preview): run-dev triggers, bearer-scoped
    ("POST", "/api/develop/compile"),
    ("POST", "/api/develop/preview"),
    ("POST", "/api/develop/freshness"),
]


def test_every_route_sample_is_exempt_or_scope_mapped() -> None:
    for method, path in _ROUTE_SAMPLES:
        assert (
            webapi.declared_permission(method, path) == webapi.EXEMPT or acceptable_scopes(method, path) is not None
        ), f"route {method} {path} is protected but neither exempt nor scope-mapped"


def test_every_literal_route_branch_in_route_is_covered() -> None:
    """Fail loudly when the router grows a path/family this table never samples.

    Pre-port this regexed ``_route``'s source for path/family literals
    (adopt-fastapi-stack D1 made dispatch declarative — the live route
    table is the same dispatch, read directly).
    """
    literal_paths: set[str] = set()
    families: set[str] = set()
    for route in webapi.iter_routes(webapi.get_app()):
        path = getattr(route, "path", None)
        if not isinstance(path, str) or not path.startswith("/api/"):
            continue
        segments = [segment for segment in path.split("/") if segment]
        families.add(segments[1])
        if "{" not in path:
            literal_paths.add(path)
    sampled_paths = {path for _, path in _ROUTE_SAMPLES}
    sampled_families = {path.split("/")[2] for path in sampled_paths if path.startswith("/api/")}
    uncovered = (literal_paths - sampled_paths) | {f"api/{name}" for name in families - sampled_families}
    assert not uncovered, f"webapi._route has routes missing from _ROUTE_SAMPLES (add samples + a mapping): {uncovered}"
