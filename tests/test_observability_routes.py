"""Readiness + metrics endpoints: probes, guard, registry caching, exposition
(add-control-plane-observability tasks 3.1-3.2-3.3-4.1).

Spec scenario -> test map (specs/control-plane-observability/spec.md):

  Liveness stays constant and public          -> TestRealGuard.test_liveness_stays_public_while_every_probe_fails
  Readiness reports dependency detail         -> test_all_dependencies_healthy... (three named checks, never bare)
  All dependencies healthy                    -> test_all_dependencies_healthy_reports_ok_with_every_check
  Artifact store unreachable                  -> test_artifact_store_down_is_503_unavailable_naming_the_store
  Audit store unreachable                     -> test_audit_store_down_is_503_unavailable_naming_the_audit_store
  Airflow unreachable                         -> test_airflow_down_is_200_degraded_naming_airflow
  Unauthenticated readiness probe answered    -> TestRealGuard.test_unauthenticated_readiness_is_200_with_status_only_body
                                               + TestRealGuard.test_unauthenticated_readiness_is_503_when_a_hard_dependency_fails
                                               + TestRealGuard.test_unauthenticated_readiness_is_200_degraded_when_only_airflow_fails
  Authenticated readiness keeps full detail   -> TestRealGuard.test_authenticated_readiness_keeps_the_full_dependency_body
  Unauthenticated metrics scrape rejected     -> TestRealGuard.test_unauthenticated_metrics_is_rejected_without_metric_text
  Authenticated scrape returns exposition     -> test_scrape_serves_prometheus_exposition_for_every_family
  Readiness results exposed as metrics        -> test_readiness_evaluation_lands_in_the_metrics_output
                                               + test_metrics_scrape_never_probes_dependencies (no probing inside)
  Approval queue observed                     -> test_approval_queue_gauges_are_computed_on_scrape

Probes are never hit over the network: Airflow is stubbed at
``airflow_api._api_request`` or the probe seam itself, always.
"""

from __future__ import annotations

import urllib.error
from datetime import UTC, datetime, timedelta

import pytest
from starlette.testclient import TestClient

from offtake import approvals, artifacts, audit, auth, credentials, documents, metrics
from offtake.orchestrators import airflow_api
from offtake.webapi import auth as webapi_auth
from offtake.webapi import observability_routes
from offtake.webapi.app import create_app

PROBES = ("_probe_store", "_probe_audit", "_probe_airflow")


@pytest.fixture(autouse=True)
def _fresh_registry():
    metrics.reset()
    yield
    metrics.reset()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _raising(exc: Exception):
    """A probe stand-in that always fails with ``exc``."""

    def probe() -> None:
        raise exc

    return probe


# --- 3.1: the four readiness spec scenarios -----------------------------------


def test_all_dependencies_healthy_reports_ok_with_every_check(monkeypatch, tmp_path, client) -> None:
    # Real store probe (existing tmp dir) + real audit probe (hermetic OFFTAKE_AUDIT_DB);
    # only Airflow is stubbed to return normally — no network in tests, ever.
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
    monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: None)
    response = client.get("/api/health/ready")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    # Never a bare success body: every dependency is named individually.
    assert set(payload) == {"status", "checks"}
    assert set(payload["checks"]) == {"artifact_store", "audit_store", "airflow"}
    for check in payload["checks"].values():
        assert check == {"status": "ok"}


def test_artifact_store_down_is_503_unavailable_naming_the_store(monkeypatch, client) -> None:
    monkeypatch.setattr(
        observability_routes,
        "_probe_store",
        _raising(artifacts.ArtifactStoreError("s3://bucket unreachable")),
    )
    monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: None)
    response = client.get("/api/health/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "unavailable"
    assert payload["checks"]["artifact_store"] == {
        "status": "error",
        "detail": "ArtifactStoreError: s3://bucket unreachable",
    }
    assert payload["checks"]["audit_store"]["status"] == "ok"
    assert payload["checks"]["airflow"]["status"] == "ok"


def test_audit_store_down_is_503_unavailable_naming_the_audit_store(monkeypatch, tmp_path, client) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
    monkeypatch.setattr(
        observability_routes,
        "_probe_audit",
        _raising(documents.CorruptDocument("head.json is not valid JSON")),
    )
    monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: None)
    response = client.get("/api/health/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "unavailable"
    assert payload["checks"]["audit_store"] == {
        "status": "error",
        "detail": "CorruptDocument: head.json is not valid JSON",
    }
    assert payload["checks"]["artifact_store"]["status"] == "ok"
    assert payload["checks"]["airflow"]["status"] == "ok"


def test_airflow_down_is_200_degraded_naming_airflow(monkeypatch, tmp_path, client) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
    monkeypatch.setattr(
        observability_routes,
        "_probe_airflow",
        _raising(urllib.error.URLError("connection refused")),
    )
    response = client.get("/api/health/ready")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["checks"]["airflow"]["status"] == "error"
    assert payload["checks"]["airflow"]["detail"].startswith("URLError: ")
    assert payload["checks"]["artifact_store"]["status"] == "ok"
    assert payload["checks"]["audit_store"]["status"] == "ok"


# --- 3.1: the real probe functions themselves ---------------------------------


def test_probe_store_stats_the_configured_root(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
    assert observability_routes._probe_store() is None  # healthy on an existing dir

    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "missing"))
    with pytest.raises(OSError, match="No such file or directory"):
        observability_routes._probe_store()


def test_probe_audit_reads_the_hermetic_location(tmp_path) -> None:
    # conftest points OFFTAKE_AUDIT_DB at a fresh tmp dir: no head yet (None),
    # but the store resolves and reads — healthy without touching any S3.
    assert audit.store_location() == tmp_path / "audit"
    assert observability_routes._probe_audit() is None


def test_probe_airflow_lists_one_run_through_the_client(monkeypatch) -> None:
    seen: dict[str, str] = {}

    def _fake(method: str, path: str, body: dict | None = None) -> dict:
        seen["path"] = path
        return {"dag_runs": [{"dag_run_id": "run-1"}]}

    monkeypatch.setattr(airflow_api, "_api_request", _fake)
    assert observability_routes._probe_airflow() is None  # return value ignored
    assert "limit=1" in seen["path"]


# --- 3.2: the real guard (conftest auth bypass shadowed, like the
# characterization file: fixture name _authenticated_by_default, fresh state) ---


class TestRealGuard:
    @pytest.fixture(autouse=True)
    def _authenticated_by_default(self, monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
        monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))  # store-backed auth state

    def test_unauthenticated_readiness_is_200_with_status_only_body(
        self, monkeypatch, tmp_path, client
    ) -> None:
        # add-probe-readiness-access: the kubelet contract — no credentials,
        # healthy dependencies (existing tmp root + hermetic audit store,
        # Airflow stubbed healthy: no network) -> 200 with the overall
        # status only, never per-dependency detail.
        monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
        monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: None)
        response = client.get("/api/health/ready")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        for leaked in ("checks", "artifact_store", "audit_store", "airflow"):
            assert leaked not in response.text

    def test_unauthenticated_readiness_is_503_when_a_hard_dependency_fails(
        self, monkeypatch, tmp_path, client
    ) -> None:
        # The configured store root does not exist: a hard dependency
        # failure still answers the probe with 503, still status-only.
        monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "missing"))
        monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: None)
        response = client.get("/api/health/ready")

        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}
        assert "checks" not in response.text

    def test_unauthenticated_readiness_is_200_degraded_when_only_airflow_fails(
        self, monkeypatch, tmp_path, client
    ) -> None:
        monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
        monkeypatch.setattr(
            observability_routes,
            "_probe_airflow",
            _raising(urllib.error.URLError("connection refused")),
        )
        response = client.get("/api/health/ready")

        assert response.status_code == 200
        assert response.json() == {"status": "degraded"}
        assert "checks" not in response.text

    def test_authenticated_readiness_keeps_the_full_dependency_body(
        self, monkeypatch, tmp_path, client
    ) -> None:
        monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
        monkeypatch.setattr(observability_routes, "_probe_airflow", lambda: None)
        cookie = f"{auth.COOKIE_NAME}={auth.create_session('test', 'password')}"  # bootstrap admin
        response = client.get("/api/health/ready", headers={"Cookie": cookie})

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert set(payload) == {"status", "checks"}
        assert set(payload["checks"]) == {"artifact_store", "audit_store", "airflow"}

    def test_unauthenticated_metrics_is_rejected_without_metric_text(self, client) -> None:
        response = client.get("/api/metrics")

        assert response.status_code == 401
        assert set(response.json()) == {"error"}
        assert "# HELP" not in response.text
        assert "offtake_" not in response.text

    def test_liveness_stays_public_while_every_probe_fails(self, monkeypatch, client) -> None:
        for name in PROBES:
            monkeypatch.setattr(
                observability_routes, name, _raising(AssertionError("liveness must not probe"))
            )
        response = client.get("/api/health")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}  # constant liveness, no dependency detail
        for dependency in ("artifact_store", "audit_store", "airflow"):
            assert metrics.get("offtake_dependency_check", dependency=dependency) is None


# --- 3.3: readiness results feed the metrics output; the scrape probes nothing -


def test_readiness_evaluation_lands_in_the_metrics_output(monkeypatch, tmp_path, client) -> None:
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path))
    monkeypatch.setattr(
        observability_routes, "_probe_airflow", _raising(urllib.error.URLError("connection refused"))
    )
    assert client.get("/api/health/ready").status_code == 200  # degraded evaluation

    response = client.get("/api/metrics")
    assert response.status_code == 200
    assert 'offtake_dependency_check{dependency="artifact_store"} 1' in response.text
    assert 'offtake_dependency_check{dependency="audit_store"} 1' in response.text
    assert 'offtake_dependency_check{dependency="airflow"} 0' in response.text


def test_metrics_scrape_never_probes_dependencies(monkeypatch, client) -> None:
    for name in PROBES:
        monkeypatch.setattr(observability_routes, name, _raising(AssertionError("scrape probed")))
    response = client.get("/api/metrics")

    assert response.status_code == 200  # readiness results come only from the registry
    assert "# HELP" in response.text


# --- 4.1: the Prometheus exposition surface -----------------------------------


def test_scrape_serves_prometheus_exposition_for_every_family(client) -> None:
    response = client.get("/api/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    text = response.text
    for name in metrics._FAMILIES:
        assert f"# HELP {name} " in text, name
        assert f"# TYPE {name} " in text, name


def test_openapi_documents_both_observability_routes(client) -> None:
    response = client.get("/api/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/health/ready" in paths
    assert "/api/metrics" in paths
    assert "get" in paths["/api/health/ready"]
    assert "get" in paths["/api/metrics"]


def test_bearer_with_a_read_scope_scrapes_metrics(monkeypatch, tmp_path, client) -> None:
    store = credentials.CredentialStore(tmp_path / "credentials.json")
    _, token = store.issue("scrape", ["artifacts:read"], subject="test")
    monkeypatch.setattr(webapi_auth, "_credential_store_instance", store)
    response = client.get("/api/metrics", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")


def test_bearer_without_a_read_scope_is_insufficient_scope(monkeypatch, tmp_path, client) -> None:
    store = credentials.CredentialStore(tmp_path / "credentials.json")
    _, token = store.issue("ci", ["ci:run"], subject="test")
    monkeypatch.setattr(webapi_auth, "_credential_store_instance", store)
    response = client.get("/api/metrics", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
    payload = response.json()
    assert payload["error"]["code"] == "insufficient_scope"
    assert set(payload["error"]) == {"code", "message"}


# --- D5: the gauges computed on every scrape ----------------------------------


def test_approval_queue_gauges_are_computed_on_scrape(monkeypatch, client) -> None:
    now = datetime.now(UTC)
    records = [
        {
            "status": "pending",
            "run_id": "a",
            "requested_at": (now - timedelta(seconds=120)).isoformat(timespec="seconds"),
        },
        {
            "status": "pending",
            "run_id": "b",
            "requested_at": (now - timedelta(seconds=30)).isoformat(timespec="seconds"),
        },
        {
            "status": "approved",
            "run_id": "c",
            "requested_at": (now - timedelta(days=2)).isoformat(timespec="seconds"),
        },
    ]
    monkeypatch.setattr(approvals, "list_records", lambda root=None: records)
    response = client.get("/api/metrics")

    assert response.status_code == 200
    assert "offtake_approvals_pending 2" in response.text
    age = metrics.get("offtake_approvals_oldest_pending_seconds")
    assert age is not None
    assert age >= 119


def test_unparsable_pending_timestamp_keeps_the_count_but_skips_the_age(
    monkeypatch, client
) -> None:
    records = [{"status": "pending", "run_id": "a", "requested_at": "not-a-timestamp"}]
    monkeypatch.setattr(approvals, "list_records", lambda root=None: records)
    response = client.get("/api/metrics")

    assert response.status_code == 200
    assert metrics.get("offtake_approvals_pending") == 1.0
    assert metrics.get("offtake_approvals_oldest_pending_seconds") is None


def test_scrape_keeps_serving_while_the_store_is_down(monkeypatch, client) -> None:
    def _down(root=None):
        raise artifacts.ArtifactStoreError("store unreachable")

    monkeypatch.setattr(approvals, "list_records", _down)
    response = client.get("/api/metrics")

    assert response.status_code == 200  # the exposition never dies with the store
    assert "# HELP" in response.text
    assert metrics.get("offtake_approvals_pending") is None
    assert metrics.get("offtake_approvals_oldest_pending_seconds") is None
