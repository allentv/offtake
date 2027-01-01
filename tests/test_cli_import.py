"""main()-level tests for ``offtake import dbt-cloud-jobs`` (add-dbcloud-import 2.1–2.3).

Every path exits 0 (file written) or 2 (configuration/refusal/validation) —
never 1. Warning lines go to stderr in the mapper's order and never change
the exit code.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import yaml

from offtake import cli
from offtake.cli_import import _output_path
from offtake.cli_parser import build_parser
from offtake.jobspec import load_job_spec

WARNING_RE = re.compile(r"^offtake: warning: job '[^']+': [^:]+: .+$")

# The spec's worked example: must emit name/schedule/select and no target.
EXAMPLE_EXPORT = {
    "jobs": [
        {
            "name": "nightly",
            "triggers": {"schedule": True},
            "schedule": {"cron": "0 3 * * *"},
            "settings": {"target_name": "dev"},
            "execute_steps": ["dbt build --select tag:daily"],
        }
    ]
}


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return project


def _export(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "export.json"
    text = payload if isinstance(payload, str) else json.dumps(payload)
    path.write_text(text)
    return path


def _run(project: Path, export: Path, *extra: str) -> int:
    return cli.main(
        ["import", "dbt-cloud-jobs", "--project", str(project), "--file", str(export), *extra]
    )


def _stderr(capfd) -> str:
    return capfd.readouterr().err


# --- 2.1: parser surface -------------------------------------------------


def test_import_help_renders(capfd):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["import", "dbt-cloud-jobs", "--help"])
    assert exc.value.code == 0
    out = capfd.readouterr().out
    for flag in (
        "--project",
        "--file",
        "--cloud-token",
        "--cloud-project-id",
        "--cloud-url",
        "--out",
        "--force",
    ):
        assert flag in out


def test_import_parser_resolves_documented_defaults(tmp_path):
    args = build_parser().parse_args(
        ["import", "dbt-cloud-jobs", "--project", str(tmp_path)]
    )
    assert args.out is None
    assert _output_path(args) == tmp_path / "offtake.jobs.yml"
    assert args.file is None
    assert args.cloud_token is None
    assert args.cloud_project_id is None
    assert args.cloud_url is None
    assert args.force is False

    custom = build_parser().parse_args(
        ["import", "dbt-cloud-jobs", "--out", "elsewhere.yml", "--file", "x.json"]
    )
    assert _output_path(custom) == Path("elsewhere.yml")
    assert custom.file == Path("x.json")


# --- 2.2: input validation + exactly-one-source --------------------------


def test_import_success_writes_valid_file(tmp_path, capfd):
    project = _project(tmp_path)
    rc = _run(project, _export(tmp_path, EXAMPLE_EXPORT))
    assert rc == cli.EXIT_OK
    out = project / "offtake.jobs.yml"
    spec = load_job_spec(out)
    nightly = spec.job("nightly")
    assert nightly.schedule == "0 3 * * *"
    assert nightly.select == "tag:daily"
    assert nightly.target == "dev"  # dev default: no target key emitted
    raw = yaml.safe_load(out.read_text())
    assert set(raw["jobs"][0]) == {"name", "schedule", "select"}
    # the only stderr lines allowed are job warnings in the pinned format
    for line in _stderr(capfd).splitlines():
        assert WARNING_RE.match(line), line


def test_import_malformed_json_exits_2_without_writing(tmp_path, capfd):
    project = _project(tmp_path)
    rc = _run(project, _export(tmp_path, "{not json"))
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


def test_existing_spec_with_several_violations_prints_all_of_them_and_exits_2(tmp_path, capfd):
    """--force validates the existing file before anything is written: every
    problem appears on stderr, one per line, in document order, exit 2
    (reconcile-validation-reporting)."""
    project = _project(tmp_path)
    bad = (
        "version: 1\n"
        "project: p\n"
        "jobs:\n"
        "  - name: nightly\n"
        "    target: prod\n"
        "    bogus: 1\n"
        "  - target: dev\n"
    )
    existing = project / "offtake.jobs.yml"
    existing.write_text(bad)

    rc = _run(project, _export(tmp_path, EXAMPLE_EXPORT), "--force")

    assert rc == cli.EXIT_CONFIG
    assert existing.read_text() == bad  # refused before any write
    err = _stderr(capfd)
    assert err.startswith("offtake: ")
    expected = [
        "jobs[0]: unknown key(s): bogus",
        "job 'nightly': target 'prod' requires 'apply: true' — only apply jobs may write prod",
        "jobs[1]: 'name' is required and must be a non-empty string",
    ]
    positions = [err.index(message) for message in expected]
    assert positions == sorted(positions)  # document order on stderr


def test_import_jobs_missing_exits_2_without_writing(tmp_path, capfd):
    project = _project(tmp_path)
    rc = _run(project, _export(tmp_path, {"not_jobs": [{"name": "x"}]}))
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


def test_import_empty_jobs_exits_2_without_writing(tmp_path, capfd):
    project = _project(tmp_path)
    rc = _run(project, _export(tmp_path, {"jobs": []}))
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


def test_import_duplicate_names_exits_2_without_writing(tmp_path, capfd):
    project = _project(tmp_path)
    payload = {"jobs": [{"name": "nightly"}, {"name": "nightly"}]}
    rc = _run(project, _export(tmp_path, payload))
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


def test_import_both_sources_exits_2(tmp_path, monkeypatch, capfd):
    project = _project(tmp_path)
    export = _export(tmp_path, EXAMPLE_EXPORT)

    def _no_network(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("network source must not be touched")

    monkeypatch.setattr("urllib.request.urlopen", _no_network)
    rc = cli.main(
        [
            "import",
            "dbt-cloud-jobs",
            "--project",
            str(project),
            "--file",
            str(export),
            "--cloud-token",
            "tok",
            "--cloud-project-id",
            "42",
        ]
    )
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


def test_import_no_source_exits_2(tmp_path, capfd):
    project = _project(tmp_path)
    rc = cli.main(["import", "dbt-cloud-jobs", "--project", str(project)])
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


def test_import_partial_cloud_source_exits_2(tmp_path, capfd):
    project = _project(tmp_path)
    rc = cli.main(
        ["import", "dbt-cloud-jobs", "--project", str(project), "--cloud-token", "tok"]
    )
    assert rc == cli.EXIT_CONFIG
    assert not (project / "offtake.jobs.yml").exists()
    assert "offtake:" in _stderr(capfd)


class _FakeResponse:
    """Minimal urlopen response: usable as a context manager or not."""

    def __init__(self, payload: object) -> None:
        self._body = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._body

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def test_import_token_fetch_matches_file_bytes(tmp_path, monkeypatch):
    payload = EXAMPLE_EXPORT
    project = _project(tmp_path)
    export = _export(tmp_path, payload)

    def _fake_urlopen(req, *a, **kw):
        return _FakeResponse(payload)

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    import offtake.dbtcloud_import as mod

    if hasattr(mod, "urlopen"):
        monkeypatch.setattr(mod, "urlopen", _fake_urlopen)

    rc_file = _run(project, export, "--out", str(tmp_path / "from_file.yml"))
    assert rc_file == cli.EXIT_OK
    rc_token = cli.main(
        [
            "import",
            "dbt-cloud-jobs",
            "--project",
            str(project),
            "--cloud-token",
            "tok",
            "--cloud-project-id",
            "42",
            "--out",
            str(tmp_path / "from_token.yml"),
        ]
    )
    assert rc_token == cli.EXIT_OK
    assert (tmp_path / "from_file.yml").read_bytes() == (
        tmp_path / "from_token.yml"
    ).read_bytes()


# --- 2.3: overwrite refusal and --force merge ---------------------------


def _hand_authored(out: Path) -> bytes:
    text = (
        "version: 1\n"
        "project: hand_project\n"
        "jobs:\n"
        "- name: local-check\n"
        "  select: tag:local\n"
        "- name: nightly\n"
        "  schedule: 0 1 * * *\n"
    )
    out.write_text(text)
    return out.read_bytes()


def test_import_existing_file_refused_without_force(tmp_path, capfd):
    project = _project(tmp_path)
    out = project / "offtake.jobs.yml"
    before = _hand_authored(out)
    rc = _run(project, _export(tmp_path, EXAMPLE_EXPORT))
    assert rc == cli.EXIT_CONFIG
    assert out.read_bytes() == before
    assert str(out) in _stderr(capfd)


def test_import_invalid_existing_file_unchanged(tmp_path, capfd):
    project = _project(tmp_path)
    out = project / "offtake.jobs.yml"
    out.write_text("version: 1\nproject: p\njobs:\n- name: broken\n  bogus_key: true\n")
    before = out.read_bytes()
    rc = _run(project, _export(tmp_path, EXAMPLE_EXPORT), "--force")
    assert rc == cli.EXIT_CONFIG
    assert out.read_bytes() == before
    assert "offtake:" in _stderr(capfd)


def test_import_force_merge_upserts_and_preserves(tmp_path, capfd):
    project = _project(tmp_path)
    out = project / "offtake.jobs.yml"
    before = _hand_authored(out)
    payload = {
        "jobs": [
            EXAMPLE_EXPORT["jobs"][0],  # replaces the existing 'nightly' in place
            {"name": "hourly", "execute_steps": ["dbt run --select tag:hourly"]},
        ]
    }
    rc = _run(project, _export(tmp_path, payload), "--force")
    assert rc == cli.EXIT_OK

    spec = load_job_spec(out)
    assert spec.version == 1
    assert spec.project == "hand_project"  # kept from the existing file
    assert [j.name for j in spec.jobs] == ["local-check", "nightly", "hourly"]
    # hand-authored job untouched, in place
    assert spec.job("local-check").select == "tag:local"
    # imported job replaced the old nightly content, in its original position
    assert spec.job("nightly").schedule == "0 3 * * *"
    assert spec.job("nightly").select == "tag:daily"
    assert spec.job("hourly").select == "tag:hourly"
    assert before  # sanity: the pre-merge bytes existed to compare against


def test_import_force_rerun_is_byte_identical(tmp_path):
    project = _project(tmp_path)
    out = project / "offtake.jobs.yml"
    _hand_authored(out)
    export = _export(tmp_path, EXAMPLE_EXPORT)
    assert _run(project, export, "--force") == cli.EXIT_OK
    first = out.read_bytes()
    assert _run(project, export, "--force") == cli.EXIT_OK
    assert out.read_bytes() == first
    # and a run against its own output converges too
    assert _run(project, export, "--force") == cli.EXIT_OK
    assert out.read_bytes() == first


def test_import_write_failure_preserves_original(tmp_path, monkeypatch, capfd):
    project = _project(tmp_path)
    out = project / "offtake.jobs.yml"
    before = _hand_authored(out)

    real_replace = os.replace
    calls = {"n": 0}

    def _flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("simulated mid-write failure")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky)
    rc = _run(project, _export(tmp_path, EXAMPLE_EXPORT), "--force")
    assert rc == cli.EXIT_CONFIG
    assert out.read_bytes() == before
    assert "offtake:" in _stderr(capfd)
    # no temp file was left behind
    assert list(project.glob(".offtake.jobs.yml.*")) == []


# --- 2.2/2.3: warning channel -------------------------------------------


def test_import_warnings_use_pinned_format_in_order(tmp_path, capfd):
    project = _project(tmp_path)
    payload = {
        "jobs": [
            {
                "name": "noisy",
                "description": "a hand-written description",
                "triggers": {"schedule": False},
                "settings": {"threads": 4},
                "execute_steps": ["dbt build --select tag:daily"],
            }
        ]
    }
    rc = _run(project, _export(tmp_path, payload))
    assert rc == cli.EXIT_OK  # warnings never fail a written import

    from offtake.dbtcloud_import import format_warning, map_jobs

    _, warnings = map_jobs(payload["jobs"], project.name)
    assert warnings, "fixture must produce at least one warning"
    expected = [format_warning(job, attr, outcome) for job, attr, outcome in warnings]
    actual = [
        line for line in _stderr(capfd).splitlines() if line.startswith("offtake: warning:")
    ]
    assert actual == expected
    assert all(WARNING_RE.match(line) for line in actual)
