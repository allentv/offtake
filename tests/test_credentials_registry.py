"""add-machine-credentials 1.2: the fail-closed route→scope registry (D4).

``acceptable_scopes`` maps a protected route to the bearer scopes that
satisfy it; ``None`` (unmapped) fails closed. These tests pin the initial
mapping and assert that every route in the live route table is either
exempt or mapped, so a new route without a registry entry fails loudly.
Split from ``tests/test_credentials.py`` (which owns the store tests) to
stay under the test-file length budget.
"""

from __future__ import annotations

import pytest

from offtake import webapi
from offtake.credentials import SCOPE_NAMES, CredentialStore, acceptable_scopes


class FakeClock:
    """Deterministic stand-in for ``time.time`` — mirrors tests/test_credentials.py."""

    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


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
    # add-control-plane-observability: operator readiness + scrape, admin-role
    # at the guard and read-scoped for a machine identity (design D4)
    ("GET", "/api/health/ready"),
    ("GET", "/api/metrics"),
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
