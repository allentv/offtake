"""add-rbac authorization: guard order, apply refinement, machine scopes (D1/D2/D5/D8).

The shared conftest authenticates and admin-seeds every request by default;
this module overrides both fixtures so the real guard runs against a real,
empty role store here.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from offtake import artifacts, auth, oidc, rbac, webapi
from offtake.webapi import route_request

PASSWORD = "correct-horse"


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


@pytest.fixture()
def triggered(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record orchestrator triggers — a denial must leave this empty."""
    calls: list[str] = []

    def fake_trigger(self, name: str, overrides: dict | None = None, run_id: str | None = None) -> str:
        calls.append(name)
        return run_id or f"{name}__20261230T000000000000"

    monkeypatch.setattr(webapi.runs.AirflowAdapter, "trigger", fake_trigger)
    return calls


def session(subject: str) -> str:
    token = auth.create_session(subject, "password")
    return f"{auth.COOKIE_NAME}={token}"


def as_role(subject: str, role: str) -> str:
    rbac.set_role(subject, role)
    return session(subject)


def verifier(username: str = "dev") -> str:
    salt = b"offtake-rbac-test"
    digest = hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), salt, 1000)
    return f"{username}:pbkdf2_sha256$1000${salt.hex()}${digest.hex()}"


def forbidden(payload) -> None:
    assert payload["error"]["code"] == "forbidden"


# --- 2.1: guard order and the uniform 403 envelope ---------------------------


def test_viewer_reads_but_cannot_trigger(jobs_file, triggered) -> None:
    cookie = as_role("sam", "viewer")

    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, cookie=cookie)
    assert status == 200

    status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)
    assert status == 403
    forbidden(payload)
    assert triggered == []  # denial happens before dispatch: no side effect


def test_developer_triggers_but_admin_routes_stay_403(jobs_file, triggered) -> None:
    cookie = as_role("sam", "developer")

    status, _ = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)
    assert status == 200
    assert triggered == ["nightly"]

    status, payload = route_request("GET", "/api/roles", cookie=cookie)
    assert status == 403
    forbidden(payload)


def test_unauthenticated_is_401_before_any_403(jobs_file) -> None:
    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file)
    assert status == 401
    assert payload["error"]["code"] == "unauthorized"


def test_empty_store_fails_closed_but_health_and_session_keep_working(jobs_file) -> None:
    cookie = session("nobody")  # authenticated, no role anywhere

    status, _ = route_request("GET", "/api/health")
    assert status == 200
    status, payload = route_request("GET", "/api/auth/session", cookie=cookie)
    assert status == 200
    assert payload["roles"] == []

    status, payload = route_request("GET", "/api/lineage", cookie=cookie)
    assert status == 403
    forbidden(payload)
    assert "no role is assigned" in payload["error"]["message"]

    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, cookie=cookie)
    assert status == 403


def test_undeclared_route_is_admin_only(jobs_file) -> None:
    developer = as_role("sam", "developer")
    status, payload = route_request("GET", "/api/nope", cookie=developer)
    assert status == 403
    forbidden(payload)

    admin = as_role("root", "admin")
    status, payload = route_request("GET", "/api/nope", cookie=admin)
    assert status == 404  # served past authorization; no route exists yet
    assert payload["error"]["code"] == "not_found"


def test_demotion_and_promotion_apply_on_the_next_request(jobs_file, triggered) -> None:
    cookie = as_role("sam", "developer")
    assert route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)[0] == 200

    rbac.set_role("sam", "viewer")  # admin demotes; same session, no re-login
    status, _ = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)
    assert status == 403
    assert triggered == ["nightly"]

    rbac.set_role("sam", "developer")  # promotion
    assert route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)[0] == 200
    assert triggered == ["nightly", "nightly"]


# --- 2.3: apply refinement (D2) ----------------------------------------------


def test_developer_cannot_trigger_an_apply_job(jobs_file, triggered) -> None:
    developer = as_role("sam", "developer")

    status, payload = route_request("POST", "/api/jobs/ship/run", jobs_file=jobs_file, cookie=developer)
    assert status == 403
    forbidden(payload)
    assert triggered == []  # no apply run queued

    admin = as_role("root", "admin")
    status, _ = route_request(
        "POST", "/api/jobs/ship/run", jobs_file=jobs_file, cookie=admin, mount=jobs_file.parent
    )
    assert status == 200
    assert triggered == ["ship"]


def test_developer_cannot_rerun_an_apply_run(monkeypatch, jobs_file, triggered) -> None:
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_run_id": run_id, "dag_id": "ship"})
    developer = as_role("sam", "developer")

    status, payload = route_request("POST", "/api/runs/ship__1/rerun", jobs_file=jobs_file, cookie=developer)
    assert status == 403
    forbidden(payload)
    assert triggered == []

    admin = as_role("root", "admin")
    status, _ = route_request(
        "POST", "/api/runs/ship__1/rerun", jobs_file=jobs_file, cookie=admin, mount=jobs_file.parent
    )
    assert status == 200
    assert triggered == ["ship"]


def test_developer_reruns_a_non_apply_run(monkeypatch, jobs_file, triggered) -> None:
    monkeypatch.setattr(webapi.runs, "find_run", lambda run_id: {"dag_run_id": run_id, "dag_id": "nightly"})
    developer = as_role("sam", "developer")

    status, _ = route_request("POST", "/api/runs/nightly__1/rerun", jobs_file=jobs_file, cookie=developer)
    assert status == 200
    assert triggered == ["nightly"]


# --- 2.4: session reports fresh roles (D8) -----------------------------------


def test_session_reports_roles_and_reflects_a_change_over_one_session() -> None:
    cookie = session("sam")
    status, payload = route_request("GET", "/api/auth/session", cookie=cookie)
    assert status == 200
    assert payload == {"subject": "sam", "method": "password", "roles": []}

    rbac.set_role("sam", "developer")
    _, payload = route_request("GET", "/api/auth/session", cookie=cookie)
    assert payload["roles"] == ["developer"]

    rbac.set_role("sam", "viewer")  # same session, next call
    _, payload = route_request("GET", "/api/auth/session", cookie=cookie)
    assert payload["roles"] == ["viewer"]


# --- 3.1: machine credential intersection (D5) -------------------------------


def test_machine_scopes_cannot_exceed_the_role(jobs_file) -> None:
    rbac.set_role("bot", "admin")
    identity = rbac.Identity("bot", kind="machine", scopes=("read",))

    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, identity=identity)
    assert status == 200  # read is inside the intersection

    status, payload = route_request("GET", "/api/environments", identity=identity)
    assert status == 403  # settings is outside the scopes
    forbidden(payload)


def test_machine_role_cannot_exceed_the_scopes(jobs_file, triggered) -> None:
    rbac.set_role("bot", "viewer")
    identity = rbac.Identity("bot", kind="machine", scopes=("run-dev",))

    status, payload = route_request(
        "POST", "/api/jobs/nightly/run", jobs_file=jobs_file, identity=identity
    )
    assert status == 403
    forbidden(payload)
    assert triggered == []


def test_unscoped_or_unknown_scope_machine_has_no_permissions(jobs_file) -> None:
    rbac.set_role("bot", "admin")
    unscoped = rbac.Identity("bot", kind="machine")
    weird = rbac.Identity("bot", kind="machine", scopes=("root", "sudo"))

    for identity in (unscoped, weird):
        status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, identity=identity)
        assert status == 403
        forbidden(payload)


def test_machine_role_revocation_denies_the_next_request(jobs_file) -> None:
    rbac.set_role("bot", "developer")
    identity = rbac.Identity("bot", kind="machine", scopes=("read", "run-dev"))
    assert route_request("GET", "/api/jobs", jobs_file=jobs_file, identity=identity)[0] == 200

    rbac.revoke_role("bot")  # credential itself untouched

    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, identity=identity)
    assert status == 403


# --- 5.1: audit emit seam (D7) ------------------------------------------------


def test_denials_and_role_mutations_emit_events(jobs_file) -> None:
    events: list[dict] = []
    rbac.register_auth_sink(events.append)
    cookie = as_role("sam", "viewer")

    status, _ = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)
    assert status == 403
    assert events == [
        {
            "kind": "authorization.denied",
            "subject": "sam",
            "permission": "run-dev",
            "route": "POST /api/jobs/nightly/run",
            "decision": "deny",
        }
    ]

    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, cookie=cookie)
    assert status == 200
    assert len(events) == 1  # allowed requests emit nothing

    admin = as_role("root", "admin")
    status, _ = route_request(
        "PUT", "/api/roles/sam", cookie=admin, body=json.dumps({"role": "developer"}).encode()
    )
    assert status == 200
    assert events[1] == {
        "kind": "role.changed",
        "actor": "root",
        "target": "sam",
        "old": "viewer",
        "new": "developer",
    }

    status, _ = route_request("DELETE", "/api/roles/sam", cookie=admin)
    assert status == 200
    assert events[2] == {
        "kind": "role.changed",
        "actor": "root",
        "target": "sam",
        "old": "developer",
        "new": None,
    }


# --- 7.2: fresh-install posture ----------------------------------------------


def test_fresh_install_fails_closed_until_a_bootstrap_admin_exists(
    monkeypatch, jobs_file
) -> None:
    monkeypatch.setenv(auth.AUTH_USERS_ENV, verifier("dev"))
    # No bootstrap set (fixture): login must still work.
    body = json.dumps({"username": "dev", "password": PASSWORD}).encode()
    status, payload = route_request("POST", "/api/auth/login", body=body, client="10.0.0.7")
    assert status == 200
    assert isinstance(payload, webapi.CookiePayload)
    cookie = payload.cookie.split(";", 1)[0]

    status, session_payload = route_request("GET", "/api/auth/session", cookie=cookie)
    assert status == 200
    assert session_payload["roles"] == []

    status, payload = route_request("GET", "/api/lineage", cookie=cookie)
    assert status == 403
    forbidden(payload)
    assert "no role is assigned" in payload["error"]["message"]

    # Restart with the bootstrap variable pointing at the local-dev account.
    monkeypatch.setenv(rbac.BOOTSTRAP_ADMINS_ENV, "dev")
    rbac.load()

    status, payload = route_request("GET", "/api/jobs", jobs_file=jobs_file, cookie=cookie)
    assert status == 200  # full access restored, same session
    assert payload["jobs"][0]["name"] == "nightly"


# --- 4.1: role-management API (D6) -------------------------------------------


def test_non_admin_cannot_manage_roles() -> None:
    rbac.set_role("sam", "developer")
    cookie = session("sam")
    for method, path in [("GET", "/api/roles"), ("PUT", "/api/roles/x"), ("DELETE", "/api/roles/x")]:
        body = json.dumps({"role": "admin"}).encode() if method == "PUT" else None
        status, payload = route_request(method, path, cookie=cookie, body=body)
        assert status == 403
        forbidden(payload)
    assert rbac.load() == {"sam": "developer"}  # store unchanged on every rejection


def test_admin_assigns_and_revokes_with_immediate_effect(jobs_file, triggered) -> None:
    root = as_role("root", "admin")
    status, payload = route_request("GET", "/api/roles", cookie=root)
    assert status == 200
    assert payload == {"roles": [{"subject": "root", "role": "admin"}]}

    status, _ = route_request(
        "PUT", "/api/roles/sam", cookie=root, body=json.dumps({"role": "developer"}).encode()
    )
    assert status == 200
    sam = session("sam")
    status, _ = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=sam)
    assert status == 200  # target's very next request runs under the new role

    status, payload = route_request("DELETE", "/api/roles/sam", cookie=root)
    assert status == 200
    assert payload["previous"] == "developer"
    status, _ = route_request("GET", "/api/jobs", jobs_file=jobs_file, cookie=sam)
    assert status == 403  # revocation took effect on the target's next request
    assert triggered == ["nightly"]


def test_invalid_role_name_is_bad_request_with_store_unchanged() -> None:
    root = as_role("root", "admin")
    rbac.set_role("sam", "viewer")

    status, payload = route_request(
        "PUT", "/api/roles/sam", cookie=root, body=json.dumps({"role": "superuser"}).encode()
    )
    assert (status, payload["error"]["code"]) == (400, "bad_request")
    status, payload = route_request("PUT", "/api/roles/sam", cookie=root, body=b"{}")
    assert (status, payload["error"]["code"]) == (400, "bad_request")

    assert rbac.load() == {"root": "admin", "sam": "viewer"}


def test_last_admin_cannot_be_demoted_or_revoked() -> None:
    root = as_role("root", "admin")

    status, payload = route_request(
        "PUT", "/api/roles/root", cookie=root, body=json.dumps({"role": "developer"}).encode()
    )
    assert (status, payload["error"]["code"]) == (409, "conflict")
    status, payload = route_request("DELETE", "/api/roles/root", cookie=root)
    assert (status, payload["error"]["code"]) == (409, "conflict")

    assert rbac.load() == {"root": "admin"}  # still exactly that admin


def test_revoking_a_subject_without_a_role_is_404() -> None:
    root = as_role("root", "admin")
    status, payload = route_request("DELETE", "/api/roles/ghost", cookie=root)
    assert (status, payload["error"]["code"]) == (404, "not_found")


# --- 3.2: an unreachable store fails closed (add-durable-control-plane-state D6) ---


def test_unreachable_role_store_is_503_and_grants_no_authorization(
    jobs_file, triggered, fake_s3, monkeypatch: pytest.MonkeyPatch
) -> None:
    from botocore.exceptions import EndpointConnectionError

    monkeypatch.setenv(rbac.ROLES_FILE_ENV, "s3://state/control-plane/roles.json")
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://state")
    cookie = session("sam")  # authentication succeeds; the role read cannot

    status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)

    assert (status, payload["error"]["code"]) == (503, "store_unavailable")
    assert triggered == []  # nothing was authorized on the strength of that failed read


def test_absent_role_store_key_keeps_the_clean_empty_behavior_not_a_503(
    jobs_file, triggered, fake_s3, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(rbac.ROLES_FILE_ENV, "s3://state/control-plane/roles.json")
    cookie = session("sam")

    status, payload = route_request("GET", "/api/auth/session", cookie=cookie)
    assert status == 200
    assert payload["roles"] == []  # reachable + absent: the clean empty answer

    status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file, cookie=cookie)
    assert (status, payload["error"]["code"]) == (403, "forbidden")
    assert triggered == []
