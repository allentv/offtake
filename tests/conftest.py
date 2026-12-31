"""Shared fixtures for the offtake test suite."""

from pathlib import Path

import pytest

JOBS_YML = """\
version: 1
project: offtake_sample
jobs:
  - name: nightly
    schedule: "0 3 * * *"
    select: "tag:daily"
    target: dev
    freshness: true
    docs_refresh: true
  - name: on-demand
    target: dev
  - name: ship
    target: prod
    apply: true
"""


@pytest.fixture()
def jobs_file(tmp_path: Path) -> Path:
    path = tmp_path / "offtake.jobs.yml"
    path.write_text(JOBS_YML)
    return path


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route tests exercise routing, not auth: treat every request as
    authenticated (add-login guard lives in tests/test_webapi_auth.py,
    which overrides this fixture to run the real guard)."""
    from offtake import auth

    monkeypatch.setattr(
        auth,
        "session_from_cookie",
        lambda cookie: {"subject": "test", "method": "password"},
    )


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Role tests exercise routing, not role administration: the real store
    runs here against an isolated file, with bootstrap seeding the bypass
    subject above so default tests hold admin. test_rbac_store.py and
    test_webapi_rbac.py override this fixture to run their own posture."""
    from offtake import rbac

    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.setenv(rbac.BOOTSTRAP_ADMINS_ENV, "test")
    rbac.load()
    rbac._SINKS.clear()


@pytest.fixture(autouse=True)
def _isolated_audit_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Every test gets its own audit store (add-audit-log): route tests emit
    real events, and none of them may write the repo's default
    ``volumes/audit`` path. Audit tests that need a specific path re-set the
    variable themselves."""
    from offtake import audit

    monkeypatch.setenv(audit.DB_ENV, str(tmp_path / "audit.db"))
