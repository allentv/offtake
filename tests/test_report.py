"""CI report contract tests (tasks 1.1–1.4): schema validation, both loader
origins, the verdict rule, CLI exit codes in both formats, and markdown/JSON
parity. No network: the run origin goes through a stubbed urlopen."""

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import jsonschema
import pytest

from offtake import cli, report

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "ci-report.schema.json").read_text())

RESULTS = [
    {"unique_id": "model.sample.ok_model", "status": "success", "message": None},
    {
        "unique_id": "model.sample.broken_model",
        "status": "fail",
        "message": "Compilation Error in model broken_model",
    },
    {"unique_id": "test.sample.not_null_id", "status": "error", "message": "null value"},
    {"unique_id": "test.sample.warn_test", "status": "warn", "message": "got 1 result"},
    {"unique_id": "model.sample.skipped_model", "status": "skipped", "message": None},
    {"unique_id": "snapshot.sample.snap", "status": "cancelled", "message": None},
]

SELECTION = {
    "modified": ["model.sample.broken_model"],
    "modified_downstream": ["model.sample.broken_model", "model.sample.ok_model"],
}

API_BASE = "http://api.test:8080"
RESULTS_URL = f"{API_BASE}/api/runs/ci_abc/artifacts/run_results.json"
SELECTION_URL = f"{API_BASE}/api/runs/ci_abc/artifacts/selection.json"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Deterministic pr/project columns: no ambient CI schema or dev identity."""
    from offtake import profiles

    for var in (
        cli.CI_SCHEMA_ENV,
        cli.API_URL_ENV,
        cli.TOKEN_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
    ):
        monkeypatch.delenv(var, raising=False)
    return


def _write_dir(path: Path, results=RESULTS, selection=SELECTION) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "run_results.json").write_text(json.dumps({"results": results}))
    if selection is not None:
        (path / "selection.json").write_text(json.dumps(selection))
    return path


class _StubResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _install_urlopen(monkeypatch, payloads: dict[str, bytes]):
    """Stub urlopen: known URLs serve bytes, anything else 404s; returns seen requests."""
    seen = []

    def urlopen(request, timeout=None):
        seen.append(request)
        body = payloads.get(request.full_url)
        if body is None:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", Message(), io.BytesIO(b""))
        return _StubResponse(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return seen


# --- 1.1 schema -------------------------------------------------------------


def test_golden_report_validates_against_committed_schema(tmp_path):
    doc = report.load_report(from_dir=_write_dir(tmp_path), project="sample", pr=42)
    jsonschema.validate(doc, SCHEMA)  # raises on any violation
    assert doc["schema_version"] == 1
    assert doc["verdict"] == "fail"
    assert doc["pr"] == 42


def test_schema_rejects_an_unknown_verdict(tmp_path):
    doc = report.load_report(from_dir=_write_dir(tmp_path), project="sample", pr=None)
    doc["verdict"] = "maybe"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(doc, SCHEMA)


# --- 1.2 loader: local origin ----------------------------------------------


def test_load_from_dir_builds_full_report(tmp_path):
    doc = report.load_report(from_dir=_write_dir(tmp_path), project="sample", pr=7)
    assert doc["project"] == "sample"
    assert doc["pr"] == 7
    assert doc["verdict"] == "fail"
    assert doc["counts"] == {
        "total": 6,
        "pass": 1,
        "fail": 1,
        "error": 1,
        "warn": 1,
        "skipped": 1,
        "other": 1,  # "cancelled" lands outside the named buckets
    }
    assert doc["results"][1]["unique_id"] == "model.sample.broken_model"
    assert doc["results"][1]["message"] == "Compilation Error in model broken_model"
    assert doc["selection"] == SELECTION
    assert doc["generated_at"].endswith("+00:00")


def test_missing_selection_is_null_and_pr_null_without_flag(tmp_path):
    doc = report.load_report(from_dir=_write_dir(tmp_path, selection=None), project="sample", pr=None)
    assert doc["selection"] is None
    assert doc["pr"] is None


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["success", "pass"], "pass"),
        (["warn", "skipped"], "pass"),
        ([], "pass"),
        (["success", "fail"], "fail"),
        (["error"], "fail"),
    ],
)
def test_verdict_is_fail_iff_any_status_fail_or_error(tmp_path, statuses, expected):
    results = [{"unique_id": f"model.p.n{i}", "status": s, "message": None} for i, s in enumerate(statuses)]
    doc = report.load_report(from_dir=_write_dir(tmp_path, results=results, selection=None), project="p", pr=None)
    assert doc["verdict"] == expected


def test_missing_run_results_names_the_input(tmp_path):
    tmp_path.mkdir(exist_ok=True)
    with pytest.raises(report.ReportError, match="run_results.json"):
        report.load_report(from_dir=tmp_path, project="p", pr=None)


def test_unparseable_run_results_names_the_input(tmp_path):
    (tmp_path / "run_results.json").write_text("{not json")
    with pytest.raises(report.ReportError, match="run_results.json"):
        report.load_report(from_dir=tmp_path, project="p", pr=None)


# --- 1.2 loader: run origin (HTTP stubbed) ----------------------------------


def test_run_origin_fetches_both_artifacts_with_auth_headers(monkeypatch):
    monkeypatch.setenv(cli.TOKEN_ENV, "otk_test")
    seen = _install_urlopen(
        monkeypatch,
        {
            RESULTS_URL: json.dumps({"results": RESULTS}).encode(),
            SELECTION_URL: json.dumps(SELECTION).encode(),
        },
    )
    doc = report.load_report(run_id="ci_abc", api_base=API_BASE, project="sample", pr=3)
    assert doc["verdict"] == "fail"
    assert doc["selection"] == SELECTION
    assert [request.full_url for request in seen] == [RESULTS_URL, SELECTION_URL]
    assert all(request.get_header("Authorization") == "Bearer otk_test" for request in seen)


def test_run_origin_missing_selection_is_null(monkeypatch):
    _install_urlopen(monkeypatch, {RESULTS_URL: json.dumps({"results": RESULTS}).encode()})
    doc = report.load_report(run_id="ci_abc", api_base=API_BASE, project="sample", pr=None)
    assert doc["selection"] is None


def test_run_origin_missing_run_results_is_report_error(monkeypatch):
    _install_urlopen(monkeypatch, {})
    with pytest.raises(report.ReportError, match="run_results.json"):
        report.load_report(run_id="ci_abc", api_base=API_BASE, project="p", pr=None)


def test_both_origins_rejected(tmp_path):
    with pytest.raises(report.ReportError, match="one origin"):
        report.load_report(from_dir=tmp_path, run_id="ci_abc", api_base=API_BASE, project="p", pr=None)


# --- 1.3 CLI exit contract --------------------------------------------------


def test_cli_report_failed_run_exits_zero_json(tmp_path, capsys):
    _write_dir(tmp_path)
    rc = cli.main(["ci", "report", "--from", str(tmp_path), "--project", str(tmp_path), "--pr", "9"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["verdict"] == "fail"
    jsonschema.validate(doc, SCHEMA)


def test_cli_report_failed_run_exits_zero_markdown(tmp_path, capsys):
    _write_dir(tmp_path)
    rc = cli.main(
        ["ci", "report", "--from", str(tmp_path), "--project", str(tmp_path), "--format", "markdown"]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Verdict: fail" in out
    assert "- model.sample.broken_model: fail" in out


def test_cli_report_absent_selection_exits_zero(tmp_path, capsys):
    _write_dir(tmp_path, selection=None)
    rc = cli.main(["ci", "report", "--from", str(tmp_path), "--project", str(tmp_path)])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["selection"] is None


def test_cli_report_missing_run_results_exits_2_naming_input(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    rc = cli.main(["ci", "report", "--from", str(empty), "--project", str(tmp_path)])
    assert rc == cli.EXIT_CONFIG
    assert "run_results.json" in capsys.readouterr().err


def test_cli_report_unparseable_input_exits_2_naming_input(tmp_path, capsys):
    _write_dir(tmp_path, selection=None)
    (tmp_path / "run_results.json").write_text("{broken")
    rc = cli.main(["ci", "report", "--from", str(tmp_path), "--project", str(tmp_path)])
    assert rc == cli.EXIT_CONFIG
    assert "run_results.json" in capsys.readouterr().err


def test_cli_report_both_origins_exits_2(tmp_path, capsys):
    _write_dir(tmp_path)
    rc = cli.main(["ci", "report", "--from", str(tmp_path), "--run", "ci_abc", "--project", str(tmp_path)])
    assert rc == cli.EXIT_CONFIG
    assert "origin" in capsys.readouterr().err


def test_cli_report_defaults_to_target_and_derives_pr(monkeypatch, tmp_path, capsys):
    (tmp_path / "dbt_project.yml").write_text("name: sample_proj\n")
    _write_dir(tmp_path / "target")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(cli.CI_SCHEMA_ENV, "offtake_ci_42")
    rc = cli.main(["ci", "report"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["project"] == "sample_proj"
    assert doc["pr"] == 42


def test_cli_report_pr_flag_wins_and_null_without_env(monkeypatch, tmp_path, capsys):
    _write_dir(tmp_path, selection=None)
    monkeypatch.setenv(cli.CI_SCHEMA_ENV, "offtake_ci_5")
    cli.main(["ci", "report", "--from", str(tmp_path), "--project", str(tmp_path), "--pr", "9"])
    assert json.loads(capsys.readouterr().out)["pr"] == 9
    monkeypatch.delenv(cli.CI_SCHEMA_ENV)
    cli.main(["ci", "report", "--from", str(tmp_path), "--project", str(tmp_path)])
    assert json.loads(capsys.readouterr().out)["pr"] is None


def test_cli_report_run_origin_uses_api_url_flag_and_env(monkeypatch, tmp_path, capsys):
    payloads = {
        RESULTS_URL: json.dumps({"results": RESULTS}).encode(),
        SELECTION_URL: json.dumps(SELECTION).encode(),
    }
    _install_urlopen(monkeypatch, payloads)
    # env convention (OFFTAKE_API_URL) supplies the default...
    monkeypatch.setenv(cli.API_URL_ENV, API_BASE)
    rc = cli.main(["ci", "report", "--run", "ci_abc", "--project", str(tmp_path)])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "fail"
    # ...and the explicit flag wins over it.
    monkeypatch.setenv(cli.API_URL_ENV, "http://wrong.test")
    rc = cli.main(["ci", "report", "--run", "ci_abc", "--api-url", API_BASE, "--project", str(tmp_path)])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "fail"


# --- 1.4 markdown parity ----------------------------------------------------


def _parse_markdown(md: str) -> dict:
    """Parse the rendering back into sections; any line outside the fixed
    vocabulary (verdict, counts, failing nodes, selection rows) fails."""
    allowed_rows = {"Counts", "Failing nodes", "Selection"}
    allowed_scalars = {"Verdict", "Failing nodes", "Selection"}
    sections: dict = {}
    current = None
    for line in md.splitlines():
        if not line:
            continue
        if line.startswith("- "):
            assert current is not None, f"row outside a section: {line!r}"
            label, sep, value = line[2:].partition(": ")
            assert sep, f"row without a label: {line!r}"
            assert label not in sections[current], f"duplicate row: {label!r}"
            sections[current][label] = value
        elif line.endswith(":"):
            header = line[:-1]
            assert header in allowed_rows, f"unexpected section: {line!r}"
            assert header not in sections, f"duplicate section: {header!r}"
            sections[header] = {}
            current = header
        else:
            header, sep, value = line.partition(": ")
            assert sep, f"unexpected line: {line!r}"
            assert header in allowed_scalars, f"unexpected line: {line!r}"
            assert header not in sections, f"duplicate line: {line!r}"
            sections[header] = value
    return sections


def test_markdown_is_a_pure_rendering_of_the_json_doc(tmp_path):
    doc = report.load_report(from_dir=_write_dir(tmp_path), project="sample", pr=42)
    sections = _parse_markdown(report.render_markdown(doc))
    # verdict matches exactly
    assert sections["Verdict"] == doc["verdict"]
    # counts match exactly, both directions
    assert {key: int(value) for key, value in sections["Counts"].items()} == doc["counts"]
    # failing nodes match exactly, both directions
    expected = {r["unique_id"]: r["status"] for r in doc["results"] if r["status"] in report.FAIL_STATUSES}
    assert sections["Failing nodes"] == expected
    # selection rows match exactly, both directions
    assert {key: (value.split(", ") if value else []) for key, value in sections["Selection"].items()} == doc[
        "selection"
    ]


def test_markdown_none_rows_when_no_failures_or_selection(tmp_path):
    passing = [{"unique_id": "model.p.ok", "status": "success", "message": None}]
    doc = report.build_report(passing, None, project="p", pr=None)
    md = report.render_markdown(doc)
    sections = _parse_markdown(md)
    # rendered as scalars, not rows: there is nothing to enumerate
    assert sections["Failing nodes"] == "none"
    assert sections["Selection"] == "none recorded"
    assert md.splitlines()[-2:] == ["Failing nodes: none", "Selection: none recorded"]
    assert sections["Verdict"] == "pass"
