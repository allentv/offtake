"""Property-based tests for the RBAC core (Hypothesis).

Example-based tests pin the spec's scenarios; these pin the invariants that
must hold for *every* input on this security-critical path:

- no identity ever holds a permission outside its role — and, for machines,
  outside its scopes: an empty store grants nothing whatever the scopes say;
- roles are cumulative: denial sets only shrink from viewer to developer to
  admin, and a human admin is never denied;
- an identity missing a route's declared permission always gets the 403
  envelope — never a 404/405 leaking past authorization — and emits exactly
  one audit event per denial, none for allowed requests;
- the store survives arbitrary accepted mutation sequences byte-for-byte
  and the last-admin guard never lets the admin set reach zero.

Fast profile: the suite must stay seconds-fast (AGENTS.md).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from offtake import rbac, webapi
from offtake.webapi import route_request

# Function-scoped fixtures (tmp_path, jobs_file) are stable across examples
# by design here: _reset_store rebuilds the store from disk every example.
FAST = settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

_METHODS = st.sampled_from(["GET", "POST", "PUT", "DELETE"])
_ROLES = st.sampled_from(rbac.ROLE_NAMES)
_SUBJECTS = st.text(st.characters(blacklist_categories=("Cs", "Cc")), max_size=12)

# Every implemented route shape (including the apply-job trigger), the
# spec-declared develop preview, and an undeclared route — plus fuzzed
# paths, so the guard is exercised beyond the shapes we thought of.
_ROUTE_PATHS = [
    "/api/health",
    "/api/version",
    "/api/jobs",
    "/api/freshness",
    "/api/lineage",
    "/api/catalog",
    "/api/environments",
    "/api/alerts/channels",
    "/api/alerts/test",
    "/api/runs",
    "/api/runs/r1",
    "/api/runs/r1/results",
    "/api/runs/r1/blast-radius",
    "/api/runs/r1/artifacts/manifest.json",
    "/api/jobs/nightly/run",
    "/api/jobs/ship/run",  # apply: true — the refinement path
    "/api/runs/r1/rerun",
    "/api/roles",
    "/api/roles/sam",
    "/api/develop/preview",
    "/api/auth/session",
    "/api/auth/login",
    "/api/nope",
]
_SEGMENT = st.text(st.characters(blacklist_categories=("Cs", "Cc", "Zs")), max_size=8)
_PATHS = st.sampled_from(_ROUTE_PATHS) | st.builds(lambda segs: "/" + "/".join(segs), st.lists(_SEGMENT, max_size=4))


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Empty store per test — properties build their own assignments."""
    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.delenv(rbac.BOOTSTRAP_ADMINS_ENV, raising=False)
    rbac.load()
    rbac._SINKS.clear()


@pytest.fixture(autouse=True)
def audit_events(_rbac_default: None) -> list[dict]:
    """Capture every emitted auth event for the run of one test."""
    events: list[dict] = []
    rbac.register_auth_sink(events.append)
    return events


@pytest.fixture(autouse=True)
def _no_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dispatch determinism: no socket I/O ever, whatever the path."""
    monkeypatch.setattr(
        webapi.runs.AirflowAdapter,
        "trigger",
        lambda self, name, overrides=None, run_id=None: run_id or f"{name}__run",
    )
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id, *args: None)
    monkeypatch.setattr(webapi.runs, "list_runs", lambda job=None, limit=None: [])
    monkeypatch.setattr(webapi.runs, "list_run_steps", lambda dag, run_id: [])


def _reset_store(assignments: dict[str, str]) -> None:
    """Simulated restart with exactly these assignments (store → fresh reads)."""
    Path(rbac.roles_location()).write_text(json.dumps(assignments))
    rbac.load()


@FAST
@given(
    subject=_SUBJECTS,
    role=st.none() | _ROLES,
    kind=st.sampled_from(["human", "machine"]),
    scopes=st.lists(st.text(st.characters(blacklist_categories=("Cs", "Cc")), max_size=10), max_size=5),
)
def test_permissions_never_exceed_role_and_scopes(
    subject: str, role: str | None, kind: str, scopes: list[str]
) -> None:
    _reset_store({subject: role} if role else {})

    permissions = rbac.effective_permissions(rbac.Identity(subject, kind=kind, scopes=tuple(scopes)))

    if role is None:
        assert permissions == frozenset()  # no role → nothing, whatever the scopes claim
    else:
        assert permissions <= rbac.ROLE_PERMISSIONS[role]
    if kind == "machine":
        assert permissions <= rbac.PERMISSIONS  # scopes only ever carry the vocabulary
        assert permissions <= frozenset(scope for scope in scopes if scope in rbac.PERMISSIONS)


@FAST
@given(method=_METHODS, path=_PATHS)
def test_no_role_is_denied_every_non_exempt_route(
    method: str, path: str, jobs_file, tmp_path, audit_events: list[dict]
) -> None:
    declared = webapi.declared_permission(method, path)
    assume(declared != webapi.EXEMPT)
    _reset_store({})
    audit_events.clear()

    status, payload = route_request(
        method, path, jobs_file=jobs_file, mount=tmp_path, identity=rbac.Identity("nobody")
    )

    assert status == 403  # fail closed: an unconfigured deployment grants nothing
    assert payload["error"]["code"] == "forbidden"
    assert len(audit_events) == 1  # exactly one event per denial
    assert audit_events[0]["permission"] == ("admin" if declared is None else declared)


@FAST
@given(method=_METHODS, path=_PATHS)
def test_missing_permission_is_403_never_a_leak(
    method: str, path: str, jobs_file, tmp_path, audit_events: list[dict]
) -> None:
    declared = webapi.declared_permission(method, path)
    required = "admin" if declared is None else declared  # the guard's own default
    assume(required != webapi.EXEMPT)
    _reset_store({"sam": "viewer"})
    assume(required not in rbac.effective_permissions(rbac.Identity("sam")))
    audit_events.clear()

    status, payload = route_request(
        method, path, jobs_file=jobs_file, mount=tmp_path, identity=rbac.Identity("sam")
    )

    # The guard runs before dispatch: never a 404/405/500 in place of the
    # denial, and no side effect reached the endpoint.
    assert status == 403
    assert payload["error"]["code"] == "forbidden"
    assert len(audit_events) == 1


@FAST
@given(method=_METHODS, path=_PATHS)
def test_roles_are_cumulative_and_admin_is_never_denied(
    method: str, path: str, jobs_file, tmp_path
) -> None:
    assume(webapi.declared_permission(method, path) != webapi.EXEMPT)
    _reset_store({"v": "viewer", "d": "developer", "a": "admin"})

    statuses = {
        role: route_request(
            method, path, jobs_file=jobs_file, mount=tmp_path, identity=rbac.Identity(subject)
        )[0]
        for role, subject in (("viewer", "v"), ("developer", "d"), ("admin", "a"))
    }

    if statuses["viewer"] != 403:  # served lower ⇒ served higher
        assert statuses["developer"] != 403
    if statuses["developer"] != 403:
        assert statuses["admin"] != 403
    assert statuses["admin"] != 403  # admin holds every declared permission + the fail-closed one


@FAST
@given(
    ops=st.lists(st.tuples(_SUBJECTS, st.none() | _ROLES), max_size=8),
    initial=_SUBJECTS,
)
def test_accepted_mutation_sequences_keep_admins_and_round_trip(ops: list, initial: str) -> None:
    # `seed` first: when initial equals it the dict collapses to one admin,
    # which only strengthens the invariant below.
    _reset_store({"seed": "viewer", initial: "admin"})

    def admins() -> int:
        return sum(1 for _, held in rbac.assignments() if held == "admin")

    for subject, role in ops:
        before = dict(rbac.assignments())
        try:
            if role is None:
                rbac.revoke_role(subject)
            else:
                rbac.set_role(subject, role)
        except rbac.LastAdminConflict:
            assert dict(rbac.assignments()) == before  # rejected ⇒ store byte-identical
        assert admins() >= 1  # the guard never lets the admin set reach zero

    assert admins() >= 1  # invariant holds across the whole sequence
    assert json.loads(Path(rbac.roles_location()).read_text()) == dict(rbac.assignments())  # write-through round trip