"""add-rbac route coverage: the permission table cannot drift from ``_route`` (D2 risk).

``declared_permission`` is a static table; ``_route`` is the dispatch that
actually serves requests. These tests walk every path branch in ``_route``'s
source (AST: exact-path literals, api prefixes, segment tokens) and require
each to classify to a declared permission or a public exemption — so a
branch added without a classification fails here, before the fail-closed
default silently turns it into an admin-only route. Split from
``test_webapi_rbac.py`` to stay under the test-file length budget.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from offtake import webapi


def _route_branch_signals() -> tuple[set[str], set[tuple[str, ...]], set[str]]:
    """(exact path literals, api prefixes, segment tokens) compared inside ``_route``."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(webapi._route)))
    exact: set[str] = set()
    prefixes: set[tuple[str, ...]] = set()
    tokens: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or not isinstance(node.ops[0], ast.Eq):
            continue
        left, right = node.left, node.comparators[0]
        if isinstance(left, ast.Name) and left.id == "path" and isinstance(right, ast.Constant) and isinstance(right.value, str):
            exact.add(right.value)
        elif (
            isinstance(left, ast.Subscript)
            and isinstance(left.value, ast.Name)
            and left.value.id == "segments"
            and isinstance(left.slice, ast.Slice)
            and isinstance(right, ast.List)
        ):
            parts = tuple(
                elt.value for elt in right.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            )
            if len(parts) == 2:
                prefixes.add(parts)
        elif (
            isinstance(left, ast.Subscript)
            and isinstance(left.value, ast.Name)
            and left.value.id == "segments"
            and isinstance(left.slice, ast.Constant)
            and isinstance(right, ast.Constant)
            and isinstance(right.value, str)
        ):
            tokens.add(right.value)
    return exact, prefixes, tokens


def _segments(path: str) -> tuple[str, ...]:
    return tuple(segment for segment in path.split("/") if segment)


# One probe per branch of _route (method as _route requires it), plus the
# spec-declared routes _route does not serve yet.
ROUTE_PROBES: list[tuple[str, str]] = [
    ("GET", "/api/health"),
    ("GET", "/api/version"),
    ("GET", "/api/auth/session"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/methods"),
    ("GET", "/api/auth/oidc/start"),
    ("GET", "/api/auth/oidc/callback"),
    ("GET", "/api/jobs"),
    ("GET", "/api/freshness"),
    ("GET", "/api/lineage"),
    ("GET", "/api/catalog"),
    ("GET", "/api/environments"),
    ("GET", "/api/alerts/channels"),
    ("POST", "/api/alerts/test"),
    ("POST", "/api/jobs/nightly/run"),
    ("POST", "/api/runs/run1/rerun"),
    ("GET", "/api/runs"),
    ("GET", "/api/runs/run1"),
    ("GET", "/api/runs/run1/results"),
    ("GET", "/api/runs/run1/blast-radius"),
    ("GET", "/api/runs/run1/artifacts/manifest.json"),
    ("POST", "/api/develop/preview"),  # add-develop-preview: spec-declared, not served yet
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
]


def test_every_route_branch_declares_a_permission() -> None:
    for method, path in ROUTE_PROBES:
        assert webapi.declared_permission(method, path) is not None, (method, path)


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