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
