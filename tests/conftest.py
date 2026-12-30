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
