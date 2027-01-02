"""add-machine-credentials guard: bearer validation, scope registry, effective authority (2.1-2.3, 3.1-3.2).

The shared conftest authenticates and admin-seeds every request by default;
this module overrides both fixtures (as tests/test_webapi_rbac.py does) so the
real session-or-bearer guard runs against a real, empty role store here.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping

import pytest

from offtake import artifacts, auth, credentials, oidc, rbac, webapi
from offtake.webapi import route_request


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the shared conftest bypass: real guard, fresh store-backed
    auth state — one isolated store root per test (add-ha D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    oidc._DISCOVERY_CACHE.clear()
    oidc._JWKS_CACHE.clear()


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Empty role store per test — no bootstrap, no leftover assignments."""
    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.delenv(rbac.BOOTSTRAP_ADMINS_ENV, raising=False)
    rbac.load()
    rbac._SINKS.clear()


@pytest.fixture(autouse=True)
def _no_airflow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run lists resolve in-process: these tests exercise the guard, not the proxy."""
    monkeypatch.setattr(webapi.runs, "list_runs", lambda job=None: [])


@pytest.fixture()
def triggered(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record orchestrator triggers — a denial must leave this empty."""
    calls: list[str] = []

    def fake_trigger(self, name: str, overrides: dict | None = None, run_id: str | None = None) -> str:
        calls.append(name)
        return run_id or f"{name}__20261230T000000000000"

    monkeypatch.setattr(webapi.runs.AirflowAdapter, "trigger", fake_trigger)
    return calls


class FakeClock:
    """Deterministic store clock for expiry (mirrors tests/test_credentials.py)."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def store(tmp_path, clock: FakeClock) -> credentials.CredentialStore:
    return credentials.CredentialStore(tmp_path / "credentials.json", clock=clock)


def bearer(token: str) -> Mapping[str, str]:
    return {"Authorization": f"Bearer {token}"}


def issue(
    store: credentials.CredentialStore,
    scopes: tuple[str, ...],
    subject: str = "bot",
    **kwargs,
) -> str:
    _, token = store.issue(f"cred-{subject}", list(scopes), subject=subject, **kwargs)
    return token


def session(subject: str) -> str:
    token = auth.create_session(subject, "password")
    return f"{auth.COOKIE_NAME}={token}"


def assert_insufficient_scope(status: int, payload) -> None:
    assert status == 403
    assert payload["error"]["code"] == "insufficient_scope"
    assert set(payload["error"]) == {"code", "message"}  # uniform envelope


# --- 2.1: bearer validation in the guard -------------------------------------


def test_valid_token_passes_without_a_session_cookie(jobs_file, store) -> None:
    rbac.set_role("bot", "viewer")
    headers = bearer(issue(store, ("artifacts:read",)))

    status, payload = route_request(
        "GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200
    assert [job["name"] for job in payload["jobs"]] == ["nightly", "on-demand", "ship"]


def test_invalid_bearer_presentations_are_401_unauthorized(jobs_file, store, clock) -> None:
    _, token = store.issue("ci", ["ci:run"], subject="ci")
    id_part = token.split("_", 2)[1]
    _, expiring = store.issue("temp", ["ci:run"], subject="ci", expires_at=clock() + 10)
    doomed_meta, doomed = store.issue("doomed", ["ci:run"], subject="ci")
    store.revoke(doomed_meta["id"])
    clock.advance(11)  # the expiring credential is now past its deadline

    cases = [
        bearer("garbage"),  # not a token at all
        bearer("otk_x"),  # prefix without id/secret segments
        bearer(f"otk_{id_part}_wrongsecret"),  # right id, wrong secret
        bearer(expiring),  # expired
        bearer(doomed),  # revoked
        {"Authorization": "Bearer"},  # scheme only, no value
        {"Authorization": "Bearer "},  # empty value
    ]
    for headers in cases:
        status, payload = route_request(
            "GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers
        )
        assert status == 401, headers
        assert payload["error"]["code"] == "unauthorized"
        assert set(payload["error"]) == {"code", "message"}


def test_basic_auth_is_never_a_machine_credential_even_with_a_valid_session(
    jobs_file, store
) -> None:
    rbac.set_role("sam", "viewer")
    cookie = session("sam")
    # The compose default Airflow password under HTTP Basic (design D7).
    value = base64.b64encode(b"airflow:offtake").decode()

    status, payload = route_request(
        "GET",
        "/api/jobs",
        jobs_file=jobs_file,
        store=store,
        cookie=cookie,
        headers={"Authorization": f"Basic {value}"},
    )
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"


def test_bearer_failure_never_falls_back_to_a_valid_session(jobs_file, store) -> None:
    rbac.set_role("sam", "viewer")
    cookie = session("sam")

    status, payload = route_request(
        "GET", "/api/jobs", jobs_file=jobs_file, store=store, cookie=cookie, headers=bearer("garbage")
    )
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"


def test_session_cookie_without_authorization_header_still_passes(jobs_file) -> None:
    rbac.set_role("sam", "viewer")
    cookie = session("sam")

    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, cookie=cookie)
    assert status == 200


def test_exempt_routes_stay_unauthenticated_with_or_without_a_bearer_header(store) -> None:
    garbage = {"Authorization": "Bearer garbage"}

    assert route_request("GET", "/api/health") == (200, {"status": "ok"})
    status, _ = route_request("GET", "/api/health", store=store, headers=garbage)
    assert status == 200  # the store is never consulted on exempt paths

    status, payload = route_request("GET", "/api/auth/methods", store=store, headers=garbage)
    assert status == 200
    assert set(payload) == {"password", "oidc"}


# --- 2.2/2.3: scope registry enforcement -------------------------------------


def test_ci_run_token_triggers_but_cannot_read_the_run_list(jobs_file, store, triggered) -> None:
    rbac.set_role("bot", "developer")
    headers = bearer(issue(store, ("ci:run",)))

    status, payload = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200
    assert payload == {"run_id": "nightly__20261230T000000000000"}
    assert triggered == ["nightly"]

    status, payload = route_request("GET", "/api/runs", jobs_file=jobs_file, store=store, headers=headers)
    assert_insufficient_scope(status, payload)
    assert triggered == ["nightly"]  # denial happens before dispatch: no side effect


def test_unmapped_protected_route_admits_no_bearer_credential(jobs_file, store) -> None:
    rbac.set_role("bot", "admin")  # even the broadest role cannot map the route
    headers = bearer(issue(store, ("artifacts:read", "ci:run", "agent:read")))

    status, payload = route_request(
        "GET", "/api/no-such-route", jobs_file=jobs_file, store=store, headers=headers
    )
    assert_insufficient_scope(status, payload)  # fail closed before the 404 would fire


@pytest.mark.parametrize("scope", ["ci:run", "agent:write"])
def test_trigger_routes_accept_either_trigger_scope(
    scope, jobs_file, store, triggered
) -> None:
    rbac.set_role("bot", "developer")
    headers = bearer(issue(store, (scope,)))

    status, _ = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200
    assert triggered == ["nightly"]


@pytest.mark.parametrize("scope", ["ci:run", "agent:write"])
def test_rerun_accepts_either_trigger_scope(scope, monkeypatch, jobs_file, store, triggered) -> None:
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_run_id": run_id, "dag_id": "nightly"})
    rbac.set_role("bot", "developer")
    headers = bearer(issue(store, (scope,)))

    status, _ = route_request(
        "POST", "/api/runs/nightly__1/rerun", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200
    assert triggered == ["nightly"]


@pytest.mark.parametrize("scope", ["artifacts:read", "agent:read"])
@pytest.mark.parametrize("path", ["/api/runs", "/api/jobs"])
def test_read_routes_accept_either_read_scope(scope, path, jobs_file, store) -> None:
    rbac.set_role("bot", "viewer")
    headers = bearer(issue(store, (scope,)))

    status, _ = route_request("GET", path, jobs_file=jobs_file, store=store, headers=headers)
    assert status == 200


def test_reserved_write_scope_is_issueable_but_opens_no_route(jobs_file, store) -> None:
    rbac.set_role("bot", "admin")
    headers = bearer(issue(store, ("artifacts:write",)))  # issuance accepts it (task 1.2 registry)

    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, store=store, headers=headers)
    assert_insufficient_scope(status, payload)


# --- 3.1/3.2: effective authority = stored scopes ∩ fresh role resolution ------


def test_role_reduction_applies_to_a_live_credential(jobs_file, store, triggered) -> None:
    rbac.set_role("bot", "developer")
    headers = bearer(issue(store, ("ci:run", "artifacts:read")))

    status, _ = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200
    status, _ = route_request("GET", "/api/runs", jobs_file=jobs_file, store=store, headers=headers)
    assert status == 200

    rbac.set_role("bot", "viewer")  # same token, narrower role: no re-issue, no re-login

    status, payload = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert_insufficient_scope(status, payload)  # NOT 401: the token itself is still valid
    assert triggered == ["nightly"]  # only the first request dispatched
    status, _ = route_request("GET", "/api/runs", jobs_file=jobs_file, store=store, headers=headers)
    assert status == 200  # viewer still holds read


def test_credential_narrower_than_roles_grants_only_its_own_scopes(
    jobs_file, store, triggered
) -> None:
    rbac.set_role("bot", "admin")
    headers = bearer(issue(store, ("artifacts:read",)))

    status, _ = route_request("GET", "/api/runs", jobs_file=jobs_file, store=store, headers=headers)
    assert status == 200

    status, payload = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert_insufficient_scope(status, payload)
    assert triggered == []  # role has run-dev; the narrower stored scope denies


def test_role_change_applies_on_the_next_request_with_the_same_token(
    jobs_file, store, triggered
) -> None:
    rbac.set_role("bot", "viewer")
    headers = bearer(issue(store, ("ci:run",)))

    status, payload = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert_insufficient_scope(status, payload)

    rbac.set_role("bot", "developer")  # fresh identity→roles resolution per request
    status, _ = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200
    assert triggered == ["nightly"]


def test_subject_without_a_role_is_denied_with_insufficient_scope(jobs_file, store) -> None:
    headers = bearer(issue(store, ("ci:run", "artifacts:read")))

    status, payload = route_request("GET", "/api/runs", jobs_file=jobs_file, store=store, headers=headers)
    assert_insufficient_scope(status, payload)


# --- audit seam for bearer denials -------------------------------------------


def test_bearer_denial_emits_an_authorization_event(jobs_file, store) -> None:
    events: list[dict] = []
    sink = events.append
    rbac.register_auth_sink(sink)
    try:
        rbac.set_role("bot", "viewer")
        headers = bearer(issue(store, ("ci:run",)))

        status, payload = route_request(
            "GET", "/api/runs", jobs_file=jobs_file, store=store, headers=headers
        )
        assert_insufficient_scope(status, payload)
        assert events == [
            {
                "kind": "authorization.denied",
                "subject": "bot",
                "permission": "read",  # the route's declared permission, as in _require_permission
                "route": "GET /api/runs",
                "decision": "deny",
                # add-audit-log extension: a credential denial names its kind,
                # so the persisted authz.denied types the principal as machine.
                "actor_kind": "machine",
            }
        ]
    finally:
        rbac._SINKS.remove(sink)


# --- apply refinement under a machine identity (integrator-directed fix) ------


def test_machine_admin_triggers_an_apply_job(jobs_file, store, triggered) -> None:
    rbac.set_role("bot", "admin")
    headers = bearer(issue(store, ("ci:run",)))

    status, _ = route_request(
        "POST",
        "/api/jobs/ship/run",
        jobs_file=jobs_file,
        store=store,
        headers=headers,
        mount=jobs_file.parent,  # gated apply persists its approval record here
    )
    assert status == 200  # guard admitted via registry+roles; the refinement
    # is evaluated against the subject's role permissions (prod-apply: admin)
    assert triggered == ["ship"]


def test_machine_developer_is_refused_an_apply_job(jobs_file, store, triggered) -> None:
    rbac.set_role("bot", "developer")  # has run-dev, lacks prod-apply
    headers = bearer(issue(store, ("ci:run",)))

    status, payload = route_request(
        "POST", "/api/jobs/ship/run", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 403
    assert payload["error"]["code"] == "forbidden"  # a failed refinement, not a scope denial
    assert triggered == []  # no apply run queued


def test_machine_rerun_of_an_apply_run_follows_the_role(
    monkeypatch, jobs_file, store, triggered
) -> None:
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_run_id": run_id, "dag_id": "ship"})
    headers = bearer(issue(store, ("ci:run",)))
    rbac.set_role("root", "admin")  # another admin, so demoting bot is legal (D6)

    rbac.set_role("bot", "admin")
    status, _ = route_request(
        "POST",
        "/api/runs/ship__1/rerun",
        jobs_file=jobs_file,
        store=store,
        headers=headers,
        mount=jobs_file.parent,  # gated apply persists its approval record here
    )
    assert status == 200
    assert triggered == ["ship"]

    rbac.set_role("bot", "developer")  # same token, live role change
    status, payload = route_request(
        "POST", "/api/runs/ship__1/rerun", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 403
    assert payload["error"]["code"] == "forbidden"
    assert triggered == ["ship"]  # the denial dispatched nothing


def test_machine_rerun_of_a_non_apply_run_needs_no_prod_apply(
    monkeypatch, jobs_file, store, triggered
) -> None:
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_run_id": run_id, "dag_id": "nightly"})
    rbac.set_role("bot", "developer")
    headers = bearer(issue(store, ("ci:run",)))

    status, _ = route_request(
        "POST", "/api/runs/nightly__1/rerun", jobs_file=jobs_file, store=store, headers=headers
    )
    assert status == 200  # non-apply rerun: the refinement never runs
    assert triggered == ["nightly"]


# --- 3.2: an unreachable credential store fails closed (add-durable-control-plane-state D6) ---


def test_unreachable_credential_store_is_503_and_grants_no_authorization(
    jobs_file, fake_s3, monkeypatch: pytest.MonkeyPatch
) -> None:
    from botocore.exceptions import EndpointConnectionError

    monkeypatch.setattr(webapi.auth, "_credential_store_instance", None)  # rebuild from the env below
    monkeypatch.setenv(credentials.STORE_ENV, "s3://state/control-plane/credentials.json")
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://state")

    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, headers=bearer("otk_dead_beef"))

    assert (status, payload["error"]["code"]) == (503, "store_unavailable")


def test_absent_credential_store_key_keeps_the_401_not_a_503(
    jobs_file, fake_s3, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(webapi.auth, "_credential_store_instance", None)
    monkeypatch.setenv(credentials.STORE_ENV, "s3://state/control-plane/credentials.json")

    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, headers=bearer("otk_dead_beef"))

    assert (status, payload["error"]["code"]) == (401, "unauthorized")
