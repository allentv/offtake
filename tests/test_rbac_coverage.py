"""add-rbac route coverage: the permission table cannot drift from the router (D2 risk).

``declared_permission`` is a static table; the router is the dispatch that
actually serves requests. These tests walk every branch of the live route
table (adopt-fastapi-stack D1 made dispatch declarative: exact paths, api
prefixes, segment tokens) and require each to classify to a declared
permission or a public exemption — so a route added without a
classification fails here, before the fail-closed default silently turns
it into an admin-only route. (Pre-port this walked ``_route``'s AST; the
route table is the same dispatch, read directly instead of through source
patterns.) Split from ``test_webapi_rbac.py`` to stay under the
test-file length budget.
"""

from __future__ import annotations

from offtake import webapi


def _route_branch_signals() -> tuple[set[str], set[tuple[str, ...]], set[str]]:
    """(exact route paths, api prefixes, static segment tokens) from the live route table."""
    exact: set[str] = set()
    prefixes: set[tuple[str, ...]] = set()
    tokens: set[str] = set()
    for route in webapi.iter_routes(webapi.get_app()):
        path = getattr(route, "path", None)
        if not isinstance(path, str) or not path.startswith("/"):
            continue
        segments = _segments(path)
        if segments[:2] == ("api", "credentials"):
            # Deliberately undeclared (None -> admin, fail-closed): the old
            # AST walk escaped it through the `family = segments[:2]` binding,
            # and this walker keeps that exclusion.
            continue
        if "{" in path:
            tokens.update(
                segment for segment in segments[2:] if not (segment.startswith("{") and segment.endswith("}"))
            )
        else:
            exact.add(path)
        if len(segments) >= 2:
            prefixes.add(segments[:2])
    return exact, prefixes, tokens


def _segments(path: str) -> tuple[str, ...]:
    return tuple(segment for segment in path.split("/") if segment)


# One probe per branch of _route (method as _route requires it), plus the
# spec-declared routes _route does not serve yet.
ROUTE_PROBES: list[tuple[str, str]] = [
    ("GET", "/api/health"),
    ("GET", "/api/health/ready"),  # add-control-plane-observability D1 readiness probe
    ("GET", "/api/metrics"),  # add-control-plane-observability D3 exposition endpoint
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
    ("GET", "/api/jobs"),
    ("GET", "/api/freshness"),
    ("GET", "/api/lineage"),
    ("GET", "/api/catalog"),
    ("GET", "/api/environments"),
    ("GET", "/api/alerts/channels"),
    ("POST", "/api/alerts/test"),
    ("POST", "/api/jobs/nightly/run"),
    ("POST", "/api/jobs/validate"),  # add-job-scaffold: side-effect-free validate
    ("GET", "/api/jobs/templates"),  # add-job-scaffold: scaffold presets
    ("POST", "/api/runs/run1/rerun"),
    ("GET", "/api/runs"),
    ("GET", "/api/runs/run1"),
    ("GET", "/api/runs/run1/results"),
    ("GET", "/api/runs/run1/logs/build"),  # add-run-log-pane: live step-log read
    ("GET", "/api/runs/run1/blast-radius"),
    ("GET", "/api/runs/run1/artifacts/manifest.json"),
    ("POST", "/api/develop/compile"),  # add-develop-preview: the bounded develop loop
    ("POST", "/api/develop/preview"),
    ("POST", "/api/develop/freshness"),
    ("GET", "/api/roles"),
    ("PUT", "/api/roles/sam"),
    ("DELETE", "/api/roles/sam"),
    ("GET", "/api/audit"),  # add-audit-log: admin-class trail read
    ("GET", "/api/apply-requests"),  # add-prod-apply-approval: pending list
    ("POST", "/api/apply-requests/run1/approve"),  # add-prod-apply-approval 4.1
    ("POST", "/api/apply-requests/run1/reject"),  # add-prod-apply-approval 4.1
    ("POST", "/api/ci/runs"),  # add-ci-runner-topology 2.5
    ("GET", "/api/ci/runs/ci_0123456789abcdef01234567"),
    ("GET", "/api/ci/topology"),
    ("GET", "/api/artifacts/proj/prod/manifest.json"),
    ("POST", "/api/artifacts/proj/prod/manifest.json"),
    ("POST", "/api/events"),  # add-ci-event-ingress: HMAC-signed, guard-exempt
]


# Deliberately undeclared by design (None -> fail-closed admin): the
# add-control-plane-observability design D4 leaves the permission map
# untouched for these two reads; the guard's undeclared default already
# demands admin, and credentials.acceptable_scopes maps both to _READ_SCOPES
# so a machine credential can scrape. Declaring them later must fail here.
_UNDECLARED_BY_DESIGN = {("GET", "/api/health/ready"), ("GET", "/api/metrics")}


def test_every_route_branch_declares_a_permission() -> None:
    for method, path in ROUTE_PROBES:
        declared = webapi.declared_permission(method, path)
        if (method, path) in _UNDECLARED_BY_DESIGN:
            assert declared is None, (method, path)  # a future declaration forces an explicit update here
        else:
            assert declared is not None, (method, path)


def test_public_routes_are_exempt_and_undeclared_routes_default_to_admin() -> None:
    for path in ("/api/health", "/api/version", "/api/auth/session", "/api/auth/login"):
        assert webapi.declared_permission("GET", path) == webapi.EXEMPT
    assert webapi.declared_permission("GET", "/api/future-thing") is None
    assert webapi.declared_permission("POST", "/api/future-thing") is None


def test_new_branch_in_route_is_unclassified_until_declared() -> None:
    exact, prefixes, tokens = _route_branch_signals()
    probed = {path for _, path in ROUTE_PROBES}
    assert exact <= probed, f"_route grew a path branch missing from ROUTE_PROBES: {sorted(exact - probed)}"
    for prefix in prefixes:
        assert any(_segments(path)[:2] == prefix for _, path in ROUTE_PROBES), (
            f"_route grew an api prefix missing from ROUTE_PROBES: {prefix}"
        )
    for token in tokens:
        assert any(token in _segments(path) for _, path in ROUTE_PROBES), (
            f"_route grew a segment token missing from ROUTE_PROBES: {token}"
        )