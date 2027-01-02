"""add-develop-preview tasks 2.1/2.3: the bounded executor over a stub dbt.

The stub is an argv-list script standing in for the ``DBT`` seam: it logs
every spawn (argv + cwd), dumps its inherited environment once, and writes
the scratch artifacts dbt actually writes (manifest.json, run_results.json,
sources.json), so these tests exercise the REAL ``handle`` flow — validate,
lease, scratch, parse, allowlist, action spawn, adapters — with no dbt
binary, no network and no warehouse.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from offtake import artifacts, develop
from offtake.webapi.payloads import ApiError

PRELUDE = """#!/usr/bin/env python3
import json, os, sys, time
argv = sys.argv[1:]
def flag(name):
    try:
        return argv[argv.index(name) + 1]
    except ValueError:
        return None
log = os.environ.get("STUB_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps({"exe": sys.argv[0], "argv": argv, "cwd": os.getcwd()}) + "\\n")
dump = os.environ.get("STUB_ENV")
if dump and not os.path.exists(dump):
    with open(dump, "w") as fh:
        json.dump(dict(os.environ), fh)
target = flag("--target-path") or "."
cmd = argv[0] if argv else ""
def write_json(name, data):
    with open(os.path.join(target, name), "w") as fh:
        json.dump(data, fh)
def load_json(name):
    with open(os.path.join(target, name)) as fh:
        return json.load(fh)
MANIFEST = {
    "nodes": {"model.p.m1": {"name": "m1", "original_file_path": "models/m1.sql"}},
    "sources": {"source.p.raw.orders": {"name": "orders", "source_name": "raw"}},
    "metadata": {"project_name": "p"},
}
"""

# The default stub: every command succeeds and writes what dbt-oss 2.0.15 writes.
BASE = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "compile":
    manifest = load_json("manifest.json")
    manifest["nodes"]["model.p.m1"]["compiled_code"] = "select 1 as id"
    write_json("manifest.json", manifest)
    write_json("run_results.json", {"results": []})
elif cmd == "show":
    print('[{"id": 1, "label": "row-one"}]')
elif cmd == "source":
    write_json("sources.json", {
        "results": [
            {"unique_id": "source.p.raw.orders", "status": "Pass"},
            {"unique_id": "source.p.raw.events", "status": "Warn"},
        ]
    })
"""


def _stub(tmp_path: Path, body: str) -> str:
    path = tmp_path / "stub_dbt"
    path.write_text(PRELUDE + body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    develop.reset_bounds()
    project = tmp_path / "project"
    project.mkdir()
    scratch_root = tmp_path / "scratchroot"
    scratch_root.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))
    monkeypatch.setenv("OFFTAKE_DUCKDB_PATH", str(tmp_path / "warehouse" / "offtake.duckdb"))
    monkeypatch.setenv(develop.DEVELOP_ROOT_ENV, str(scratch_root))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "spawn_log.jsonl"))
    monkeypatch.setenv("STUB_ENV", str(tmp_path / "child_env.json"))
    monkeypatch.delenv("OFFTAKE_DEVELOP_SLOTS", raising=False)
    monkeypatch.delenv("OFFTAKE_DEV_USER", raising=False)
    monkeypatch.delenv("OFFTAKE_DEV_PATH", raising=False)
    monkeypatch.delenv("OFFTAKE_DEV_SCHEMA", raising=False)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))


@pytest.fixture()
def tmp(tmp_path: Path) -> Path:
    return tmp_path


def _spawn_log(tmp_path: Path) -> list[dict]:
    path = tmp_path / "spawn_log.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _commands(tmp_path: Path) -> list[str]:
    return [entry["argv"][0] for entry in _spawn_log(tmp_path)]


# --- success flows -----------------------------------------------------------


def test_compile_success_returns_the_pinned_payload(tmp: Path) -> None:
    status, payload = develop.handle("compile", b'{"select": "m1"}', "alice")
    assert status == 200
    assert set(payload) == {"ok", "select", "node", "environment", "compiled_sql", "duration_seconds"}
    assert payload["ok"] is True
    assert payload["select"] == "m1"
    assert payload["node"] == "m1"
    assert payload["environment"] == "dev-alice"
    assert payload["compiled_sql"] == "select 1 as id"
    assert isinstance(payload["duration_seconds"], float)
    assert payload["duration_seconds"] >= 0
    assert _commands(tmp) == ["parse", "compile"]


def test_preview_success_returns_the_pinned_payload(tmp: Path) -> None:
    status, payload = develop.handle("preview", b'{"select": "m1", "limit": 10}', "bob")
    assert status == 200
    assert set(payload) == {
        "ok", "select", "node", "environment", "rows", "row_count", "limit", "truncated", "duration_seconds",
    }
    assert payload["ok"] is True
    assert payload["rows"] == [{"id": 1, "label": "row-one"}]
    assert payload["row_count"] == 1
    assert payload["limit"] == 10
    assert payload["truncated"] is False
    assert payload["environment"] == "dev-bob"
    show_argv = _spawn_log(tmp)[-1]["argv"]
    assert show_argv[:7] == ["show", "--select", "m1", "--limit", "10", "--output", "json"]


def test_preview_defaults_the_limit_to_100(tmp: Path) -> None:
    _, payload = develop.handle("preview", b'{"select": "m1"}', "bob")
    assert payload["limit"] == 100
    assert _spawn_log(tmp)[-1]["argv"][4] == "100"


def test_freshness_success_is_results_only(tmp: Path) -> None:
    status, payload = develop.handle("freshness", b"{}", "carol")
    assert status == 200
    assert set(payload) == {"ok", "results", "duration_seconds"}  # no select key on freshness
    assert payload["ok"] is True
    assert payload["results"] == [
        {"source": "raw", "status": "pass"},
        {"source": "raw", "status": "warn"},
    ]
    assert _commands(tmp) == ["parse", "source"]


def test_freshness_with_select_uses_dbt_source_syntax(tmp: Path) -> None:
    _, payload = develop.handle("freshness", b'{"select": "raw"}', "carol")
    assert payload["ok"] is True
    freshness_argv = _spawn_log(tmp)[-1]["argv"]
    assert freshness_argv[:3] == ["source", "freshness", "--quiet"]
    assert freshness_argv[3:5] == ["--select", "source:raw"]


# --- dbt failures are data (200 ok:false), never the envelope ----------------


def test_compile_failure_is_structured_errors(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "compile":
    write_json("run_results.json", {
        "results": [{"unique_id": "model.p.m1", "status": "error", "message": "Compilation Error"}]
    })
    sys.stderr.write("=================== Errors and Warnings ====================\\n")
    sys.stderr.write("[error] [DependencyNotFound (dbt1048)]: Ref 'nope' not found in project.\\n")
    sys.exit(1)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp, body))
    status, payload = develop.handle("compile", b'{"select": "m1"}', "alice")
    assert status == 200
    assert set(payload) == {"ok", "select", "errors", "duration_seconds"}
    assert payload["ok"] is False
    assert payload["errors"] == [
        {
            "node": "m1",
            "message": "Compilation Error: [DependencyNotFound (dbt1048)]: Ref 'nope' not found in project.",
        }
    ]


def test_preview_failure_is_structured_not_a_500(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "show":
    sys.stderr.write("=================== Errors and Warnings ====================\\n")
    sys.stderr.write("[error] [Generic (dbt1000)]: Catalog Error: relation does not exist\\n")
    sys.exit(1)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp, body))
    status, payload = develop.handle("preview", b'{"select": "m1"}', "alice")
    assert status == 200
    assert set(payload) == {"ok", "select", "errors", "duration_seconds"}
    assert payload["ok"] is False
    assert payload["errors"] == [
        {"node": "m1", "message": "[Generic (dbt1000)]: Catalog Error: relation does not exist"}
    ]


def test_parse_failure_is_ok_false_without_touching_the_action(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = """
if cmd == "parse":
    sys.stderr.write("[error] [MacroSyntaxInvalid (dbt1502)]: Failed to render SQL syntax error\\n")
    sys.exit(1)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp, body))
    status, payload = develop.handle("compile", b'{"select": "m1"}', "alice")
    assert status == 200
    assert payload["ok"] is False
    assert payload["errors"] == [
        {"node": "m1", "message": "[MacroSyntaxInvalid (dbt1502)]: Failed to render SQL syntax error"}
    ]
    assert _commands(tmp) == ["parse"]  # never reached the compile spawn
    assert list((tmp / "scratchroot").iterdir()) == []  # scratch removed in finally


def test_freshness_failure_is_ok_false_errors_without_select(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "source":
    write_json("sources.json", {"results": [{"unique_id": "source.p.raw.orders", "status": "Error"}]})
    sys.stderr.write("[error] [StaleSource (dbt1063)]: Stale source source.p.raw.orders\\n")
    sys.exit(1)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp, body))
    status, payload = develop.handle("freshness", b"{}", "carol")
    assert status == 200
    assert set(payload) == {"ok", "errors", "duration_seconds"}
    assert payload["ok"] is False
    assert payload["errors"] == [
        {"node": "orders", "message": "[StaleSource (dbt1063)]: Stale source source.p.raw.orders"}
    ]


# --- the manifest allowlist: a miss is 404 with nothing executed -------------


def test_unknown_node_is_404_and_only_parse_ran(tmp: Path) -> None:
    with pytest.raises(ApiError) as excinfo:
        develop.handle("compile", b'{"select": "ghost"}', "alice")
    assert (excinfo.value.status, excinfo.value.code) == (404, "not_found")
    assert _commands(tmp) == ["parse"]  # compile never spawned
    assert list((tmp / "scratchroot").iterdir()) == []  # scratch removed


def test_unknown_source_is_404_for_freshness(tmp: Path) -> None:
    with pytest.raises(ApiError) as excinfo:
        develop.handle("freshness", b'{"select": "missing_src"}', "carol")
    assert (excinfo.value.status, excinfo.value.code) == (404, "not_found")
    assert _commands(tmp) == ["parse"]  # freshness never spawned


# --- argv / cwd / scratch / environment guarantees ---------------------------


def test_argv_is_absolute_and_scoped_to_the_scratch(tmp: Path) -> None:
    develop.handle("compile", b'{"select": "m1"}', "alice")
    project = (tmp / "project").resolve()
    for entry in _spawn_log(tmp):
        argv = entry["argv"]
        assert entry["exe"].endswith("stub_dbt")  # spawned directly — no shell in between
        assert entry["cwd"] == str(project)
        assert argv[argv.index("--project-dir") + 1] == str(project)  # absolute (mirror cli_core)
        assert argv[argv.index("--profiles-dir") + 1] == str(project)
        scratch = Path(argv[argv.index("--target-path") + 1])
        assert scratch.is_absolute()
        assert scratch.parent == tmp / "scratchroot"  # per-request, never target/ in the project
        assert argv[argv.index("--log-path") + 1] == str(scratch)  # target == log == scratch
        assert not str(scratch).startswith(str(project))


def test_child_env_carries_the_identity_and_never_touches_the_server_env(tmp: Path) -> None:
    develop.handle("compile", b'{"select": "m1"}', "alice")
    child = json.loads((tmp / "child_env.json").read_text())
    assert child["OFFTAKE_DEV_USER"] == "alice"
    assert child["OFFTAKE_DEV_PATH"] == str((tmp / "warehouse" / "dev" / "alice.duckdb").resolve())
    assert child["OFFTAKE_DEV_SCHEMA"] == "dbt_alice"
    assert (tmp / "warehouse" / "dev").is_dir()  # ensure_workspace_dir ran
    # the server process environment is untouched (D3)
    assert "OFFTAKE_DEV_USER" not in os.environ
    assert "OFFTAKE_DEV_PATH" not in os.environ


def test_identity_is_sanitized_into_the_workspace(tmp: Path) -> None:
    _, payload = develop.handle("compile", b'{"select": "m1"}', "Alice Smith!")
    assert payload["environment"] == "dev-Alice_Smith"
    child = json.loads((tmp / "child_env.json").read_text())
    assert child["OFFTAKE_DEV_USER"] == "Alice_Smith"
    assert child["OFFTAKE_DEV_SCHEMA"] == "dbt_Alice_Smith"


def test_server_warehouse_derives_schema_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OFFTAKE_WAREHOUSE_TYPE", "postgres")
    monkeypatch.setenv("OFFTAKE_DB_HOST", "db.internal")
    monkeypatch.setenv("OFFTAKE_DB_NAME", "warehouse")
    monkeypatch.setenv("OFFTAKE_DB_USER", "offtake")
    monkeypatch.setenv("OFFTAKE_DB_PASSWORD", "secret")
    env = develop.child_env("alice")
    assert env["OFFTAKE_DEV_SCHEMA"] == "dbt_alice"
    assert "OFFTAKE_DEV_PATH" not in env  # a server warehouse has no file to point at


# --- preview byte cap through the full flow ----------------------------------


def test_wide_preview_rows_are_capped_through_the_full_flow(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "show":
    print(json.dumps([{"id": n, "blob": "x" * 5000} for n in range(400)]))
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp, body))
    _, payload = develop.handle("preview", b'{"select": "m1", "limit": 1000}', "alice")
    size = len(json.dumps(payload).encode("utf-8"))
    assert size <= develop.MAX_RESPONSE_BYTES
    assert payload["truncated"] is True
    assert payload["row_count"] == len(payload["rows"]) < 400
    assert payload["rows"][0]["id"] == 0  # head rows survive