"""Envelope contract and packaged-resource tests (add-ci-event-ingress tasks 1.1/1.2).

The committed schema at ``src/offtake/schemas/event-envelope-v1.json`` IS
the wire contract (design D2): the samples below are what senders may rely
on, and the version rule (``v == 1``) deliberately lives in code — the
schema accepts any ``v >= 1`` so an unsupported version can be answered
with the distinct ``unsupported_version`` error instead of a generic
validation failure.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from offtake import events


def _envelope(event_type: str = "pr.opened", **overrides) -> dict:
    payload = {"pr": 42, "branch": "feat/x", "commit": "abc123", "project": "sample"}
    if event_type == "pr.closed":
        payload["merged"] = True
    envelope = {
        "v": 1,
        "type": event_type,
        "id": "evt-1",
        "occurred_at": "2027-01-01T00:00:00Z",
        "payload": payload,
    }
    envelope.update(overrides)
    return envelope


@pytest.mark.parametrize("event_type", ["pr.opened", "pr.pushed", "pr.closed"])
def test_schema_accepts_a_valid_sample_of_each_event_type(event_type: str) -> None:
    assert events.envelope_errors(_envelope(event_type)) == []


def test_schema_rejects_a_missing_required_field() -> None:
    envelope = _envelope()
    del envelope["payload"]["branch"]
    problems = events.envelope_errors(envelope)
    assert problems, "missing payload.branch must violate the schema"
    assert "branch" in problems[0]


def test_schema_rejects_pr_closed_without_merged() -> None:
    envelope = _envelope("pr.closed")
    del envelope["payload"]["merged"]
    problems = events.envelope_errors(envelope)
    assert any("merged" in problem for problem in problems), problems


def test_schema_ignores_unrecognized_fields_within_a_supported_version() -> None:
    envelope = _envelope(extra_top_level="from a newer sender")
    envelope["payload"]["extra_payload_field"] = "ignored"
    assert events.envelope_errors(envelope) == []


def test_version_rule_is_code_not_schema() -> None:
    # D2: v >= 1 passes the schema; the pipeline then rejects v != 1 with
    # unsupported_version naming the supported major.
    assert events.envelope_errors(_envelope(v=2)) == []
    assert events.envelope_errors(_envelope(v=0)) != []


def test_envelope_schema_resource_resolves_from_an_installed_package(tmp_path: Path) -> None:
    """Task 1.2: the schema ships as package data, so an installed
    (non-editable) import path resolves it via ``importlib.resources``.

    The wheel layout is the package directory copied wholesale into
    site-packages — mirrored here by copying the package tree and importing
    from that relocated path instead of the repo checkout.
    """
    import offtake

    site = tmp_path / "site"
    shutil.copytree(
        Path(offtake.__file__).parent, site / "offtake", ignore=shutil.ignore_patterns("__pycache__")
    )
    code = (
        "import json\n"
        "import offtake\n"
        "from importlib.resources import files\n"
        f"assert offtake.__file__.startswith({str(site)!r}), offtake.__file__\n"
        "path = files('offtake').joinpath('schemas').joinpath('event-envelope-v1.json')\n"
        "print(json.loads(path.read_text(encoding='utf-8'))['title'])\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        check=False,
        text=True,
        env={**os.environ, "PYTHONPATH": str(site)},
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Offtake CI event envelope"
