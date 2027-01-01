"""add-job-scaffold tasks 3.1/3.2/3.3: validate + templates over in-process routing.

No socket: every request goes through the pure ``route_request`` facade into
the real FastAPI app — the real guard, the real body dependency, the real
envelope handlers. The endpoints are side-effect-free by contract, so the
side-effect case snapshots the project directory before and after.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from offtake import auth, rbac
from offtake.jobspec import JOB_TEMPLATES
from offtake.webapi import route_request

VALID_YAML = """\
version: 1
project: your_project
jobs:
  - name: nightly
    schedule: "0 3 * * *"
    target: dev
"""

RULE_VIOLATION_YAML = "version: 1\nproject: p\njobs:\n  - name: ship\n    target: prod\n"
BROKEN_YAML = "version: 1\nproject: p\njobs:\n  - name: 'nightly\n"


def _json(text: str) -> bytes:
    return json.dumps({"yaml": text}).encode("utf-8")


def _validate(body: bytes | None, **kwargs) -> tuple[int, dict]:
    return route_request("POST", "/api/jobs/validate", body=body, **kwargs)


# --- task 3.1: body plumbing (D4 — already complete in the FastAPI stack) ----


def test_bodyless_post_still_routes_exactly_as_before(jobs_file: Path, monkeypatch: pytest.MonkeyPatch):
    """An existing bodyless POST keeps working with the body seam absent."""
    triggered: list[str] = []

    def fake_trigger(self, name, overrides=None, run_id=None):
        triggered.append(name)
        return run_id or f"{name}__20260101T000000000000"

    monkeypatch.setattr("offtake.webapi.runs.AirflowAdapter.trigger", fake_trigger)
    status, payload = route_request("POST", "/api/jobs/nightly/run", jobs_file=jobs_file)
    assert status == 200
    assert payload["run_id"].startswith("nightly")
    assert triggered == ["nightly"]


def test_a_body_reaches_the_router_intact():
    """The facade's body= seam delivers the exact bytes to the handler."""
    status, payload = _validate(_json(VALID_YAML))
    assert status == 200
    assert payload["project"] == "your_project"
    # absence is handled, not a crash: no body → invalid_request
    status, payload = _validate(None)
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"


# --- task 3.2: the four validate outcomes ------------------------------------


def test_valid_spec_returns_a_structured_summary():
    status, payload = _validate(_json(VALID_YAML))
    assert status == 200
    assert payload == {
        "valid": True,
        "version": 1,
        "project": "your_project",
        "jobs": [{"name": "nightly", "schedule": "0 3 * * *", "target": "dev", "apply": False}],
    }


def test_summary_carries_parsed_defaults_for_absent_fields():
    status, payload = _validate(_json("version: 1\nproject: p\njobs:\n  - name: manual_job\n"))
    assert status == 200
    assert payload["jobs"] == [{"name": "manual_job", "schedule": None, "target": "dev", "apply": False}]


def test_rule_violation_is_invalid_job_spec_with_the_field_path():
    status, payload = _validate(_json(RULE_VIOLATION_YAML))
    assert status == 400
    assert payload["error"]["code"] == "invalid_job_spec"
    assert payload["error"]["field"] == "jobs[0].target"
    assert "apply: true" in payload["error"]["message"]
    # Single violation: the ratified keys stay on the first (only) problem.
    assert payload["error"]["problems"] == [
        {"message": payload["error"]["message"], "field": "jobs[0].target"}
    ]


def test_several_violations_are_reported_as_an_ordered_problem_list():
    yaml_text = (
        "version: 1\n"
        "project: p\n"
        "jobs:\n"
        "  - name: a\n"
        "    target: prod\n"
        "    bogus: 1\n"
        "  - target: dev\n"
    )
    status, payload = _validate(_json(yaml_text))
    assert status == 400
    error = payload["error"]
    assert error["code"] == "invalid_job_spec"
    assert [p["field"] for p in error["problems"]] == [
        "jobs[0]",
        "jobs[0].target",
        "jobs[1].name",
    ]
    assert error["field"] == "jobs[0]"
    assert error["message"] == error["problems"][0]["message"]
    assert all(p["message"] for p in error["problems"])


def test_malformed_yaml_is_invalid_yaml_with_position():
    status, payload = _validate(_json(BROKEN_YAML))
    assert status == 400
    assert payload["error"]["code"] == "invalid_yaml"
    assert payload["error"]["line"] == 5  # 1-based
    assert payload["error"]["column"] == 1


@pytest.mark.parametrize(
    "body",
    [None, b"not json", b"[]", b"{}", b'{"yaml": 5}', b'{"yaml": null}', b'{"yaml": ["x"]}'],
)
def test_missing_or_non_string_input_is_invalid_request(body: bytes | None):
    status, payload = _validate(body)
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"


def test_validate_writes_no_repo_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "offtake.jobs.yml").write_text(VALID_YAML)
    (project / "models").mkdir()
    (project / "models" / "orders.sql").write_text("select 1")
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))

    def snapshot() -> dict[str, tuple[int, bytes]]:
        return {
            str(path.relative_to(project)): (path.stat().st_mtime_ns, path.read_bytes())
            for path in sorted(project.rglob("*"))
            if path.is_file()
        }

    before = snapshot()
    for body in (
        _json(VALID_YAML),
        _json(RULE_VIOLATION_YAML),
        _json(BROKEN_YAML),
        b"not json",
        None,
    ):
        status, _ = _validate(body)
        assert status in (200, 400)
    assert snapshot() == before  # same files, same mtimes, same bytes


def test_validate_never_reads_the_jobs_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A project directory without any job file still validates fine."""
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(tmp_path))
    status, payload = _validate(_json(VALID_YAML))
    assert status == 200
    assert payload["valid"] is True


# --- task 3.3: the templates endpoint ----------------------------------------


def test_templates_default_returns_all_three_presets():
    status, payload = route_request("GET", "/api/jobs/templates")
    assert status == 200
    assert payload["presets"] == dict(JOB_TEMPLATES)
    assert set(payload["presets"]) == {"nightly", "manual", "apply"}


def test_preset_query_narrows_the_response():
    status, payload = route_request("GET", "/api/jobs/templates?preset=manual")
    assert status == 200
    assert set(payload["presets"]) == {"manual"}
    assert payload["presets"]["manual"] == JOB_TEMPLATES["manual"]


def test_unknown_preset_is_404_naming_it():
    status, payload = route_request("GET", "/api/jobs/templates?preset=bogus")
    assert status == 404
    assert payload["error"]["code"] == "not_found"
    assert "bogus" in payload["error"]["message"]


def test_templates_never_read_or_write_the_repo_job_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))  # no job file here
    status, payload = route_request("GET", "/api/jobs/templates")
    assert status == 200
    assert set(payload["presets"]) == {"nightly", "manual", "apply"}
    assert list(project.iterdir()) == []  # nothing created, nothing read


@pytest.mark.parametrize("preset", ["nightly", "manual", "apply"])
def test_every_returned_template_round_trips_through_validate(preset: str):
    status, payload = route_request("GET", f"/api/jobs/templates?preset={preset}")
    assert status == 200
    status, result = _validate(_json(payload["presets"][preset]))
    assert status == 200, result
    assert result["valid"] is True


# --- permission: read for both endpoints (task 3.2/3.3, pinned contract 6) ---


def _as_subject(monkeypatch: pytest.MonkeyPatch, subject: str) -> str:
    monkeypatch.setattr(auth, "session_from_cookie", lambda cookie: {"subject": subject, "method": "password"})
    return "session=anything"


def test_viewer_reaches_both_endpoints(monkeypatch: pytest.MonkeyPatch):
    cookie = _as_subject(monkeypatch, "sam")
    rbac.set_role("sam", "viewer")

    status, payload = _validate(_json(VALID_YAML), cookie=cookie)
    assert status == 200
    assert payload["valid"] is True

    status, payload = route_request("GET", "/api/jobs/templates", cookie=cookie)
    assert status == 200
    assert set(payload["presets"]) == {"nightly", "manual", "apply"}


def test_below_viewer_is_denied_before_any_validation(monkeypatch: pytest.MonkeyPatch):
    cookie = _as_subject(monkeypatch, "nobody")  # authenticated, no role anywhere

    # Broken YAML would be 400 invalid_yaml and an unknown preset 404 if the
    # handlers ran; 403 on both proves the denial happens before validation.
    status, payload = _validate(_json(BROKEN_YAML), cookie=cookie)
    assert status == 403
    assert payload["error"]["code"] == "forbidden"

    status, payload = route_request("GET", "/api/jobs/templates?preset=bogus", cookie=cookie)
    assert status == 403
    assert payload["error"]["code"] == "forbidden"
