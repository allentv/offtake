"""add-develop-preview task 2.3/2.4: dbt-output adapters + the response cap.

The fixtures here are pinned to the shapes dbt-oss 2.0.15 (the runner's
pin) actually produced against a throwaway copy of examples/sample_project:
the ``dbt show --output json`` stdout, the compile run_results/stderr pair,
the ``sources.json`` freshness document, and the compiled-SQL layout. The
API JSON shape never changes; only these adapters absorb dbt's internals.
"""

from __future__ import annotations

import json
from pathlib import Path

from offtake import develop

# --- observed: `dbt show --output json --quiet` stdout (dbt-oss 2.0.15) ------

SHOW_QUIET = '[{"id":1,"label":"offtake"}]\n'

SHOW_WITH_BANNER = """\
   dbt-oss 2.0.15
   Loading profiles.yml
   Started resolving packages from packages.yml
  Finished [  0.00s] resolving packages from packages.yml
[{"id":1,"label":"offtake"}]
 Succeeded model dbt_testuser.my_first_dbt_model (view) [1 of 1 in 0.12s]

==================== Execution Summary =====================
Finished 'show' successfully for target 'dev' [301ms]
"""

SHOW_WITH_ADVISORY = (
    "suggestion: Run 'dbt deps' to see the latest dbt v2 compatible packages.\n"
    '[{"id":1},{"id":2}]\n'
)

# --- observed: compile failure artifacts -------------------------------------

COMPILE_FAIL_STDERR = """
=================== Errors and Warnings ====================
[error] [DependencyNotFound (dbt1048)]: Ref 'does_not_exist' not found in project. Searched for 'offtake_sample.does_not_exist, does_not_exist'
  --> models/example/bad_ref_model.sql:1:15
"""

COMPILE_FAIL_RUN_RESULTS = {
    "metadata": {"dbt_version": "2.0.15"},
    "results": [
        {
            "unique_id": "model.offtake_sample.bad_ref_model",
            "status": "error",
            "message": "Compilation Error",
            "thread_id": "main",
            "execution_time": 0.2,
        }
    ],
    "args": {"which": "compile"},
}

SHOW_FAIL_STDERR = """
=================== Errors and Warnings ====================
[error] [Generic (dbt1000)]: Internal: Catalog Error: Table with name table_that_was_never_built does not exist!
Did you mean "information_schema.tables"?

LINE 3:   select * from table_that_was_never_built
                        ^ (sqlstate: [0, 0, 0, 0, 0], vendor_code: -2147483648)
"""

# --- observed: freshness document (dbt-oss 2.0.15 writes sources.json) -------

SOURCES_JSON = {
    "metadata": {"dbt_version": "2.0.15"},
    "results": [
        {"unique_id": "source.offtake_sample.events_src.fresh_events", "status": "Pass"},
        {"unique_id": "source.offtake_sample.events_src.recent_events", "status": "Warn"},
        {"unique_id": "source.offtake_sample.events_src.stale_events", "status": "Error"},
    ],
}

FRESHNESS_STDERR = """
=================== Errors and Warnings ====================
[warning] [StaleSource (dbt1063)]: Stale source source.offtake_sample.events_src.recent_events
  --> models/example/sources.yml
[error] [StaleSource (dbt1063)]: Stale source source.offtake_sample.events_src.stale_events
  --> models/example/sources.yml
"""


def _manifest() -> dict:
    return {
        "nodes": {
            "model.offtake_sample.bad_ref_model": {
                "name": "bad_ref_model",
                "original_file_path": "models/example/bad_ref_model.sql",
            },
            "model.offtake_sample.my_first_dbt_model": {
                "name": "my_first_dbt_model",
                "original_file_path": "models/example/my_first_dbt_model.sql",
            },
        },
        "sources": {
            "source.offtake_sample.events_src.fresh_events": {"name": "fresh_events", "source_name": "events_src"},
            "source.offtake_sample.events_src.recent_events": {"name": "recent_events", "source_name": "events_src"},
            "source.offtake_sample.events_src.stale_events": {"name": "stale_events", "source_name": "events_src"},
        },
        "metadata": {"project_name": "offtake_sample", "dbt_version": "2.0.15"},
    }


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# --- dbt show adapter --------------------------------------------------------


def test_show_quiet_stdout_is_exactly_the_row_array() -> None:
    assert develop.adapt_show(SHOW_QUIET) == [{"id": 1, "label": "offtake"}]


def test_show_tolerates_the_unquiet_banner_around_the_array() -> None:
    assert develop.adapt_show(SHOW_WITH_BANNER) == [{"id": 1, "label": "offtake"}]


def test_show_tolerates_an_advisory_line_before_the_array() -> None:
    assert develop.adapt_show(SHOW_WITH_ADVISORY) == [{"id": 1}, {"id": 2}]


def test_show_empty_result_is_no_rows_not_a_failure() -> None:
    assert develop.adapt_show("[]\n") == []


def test_show_unrecognizable_output_is_none() -> None:
    for stdout in ("", "   \n", "not json at all", "[{broken", '{"rows": nope}'):
        assert develop.adapt_show(stdout) is None


# --- run_results / stderr error adapters -------------------------------------


def test_compile_error_enriches_the_generic_message_with_the_stderr_detail(tmp_path: Path) -> None:
    _write_json(tmp_path / "run_results.json", COMPILE_FAIL_RUN_RESULTS)
    errors = develop._run_errors(tmp_path, _manifest(), "bad_ref_model", COMPILE_FAIL_STDERR)
    assert errors == [
        {
            "node": "bad_ref_model",
            "message": (
                "Compilation Error: [DependencyNotFound (dbt1048)]: Ref 'does_not_exist' not found "
                "in project. Searched for 'offtake_sample.does_not_exist, does_not_exist'"
            ),
        }
    ]


def test_run_errors_keep_dbt_message_without_stderr_detail(tmp_path: Path) -> None:
    _write_json(tmp_path / "run_results.json", COMPILE_FAIL_RUN_RESULTS)
    errors = develop._run_errors(tmp_path, _manifest(), "bad_ref_model", "some unrelated chatter")
    assert errors == [{"node": "bad_ref_model", "message": "Compilation Error"}]


def test_run_errors_without_error_entries_is_empty(tmp_path: Path) -> None:
    _write_json(tmp_path / "run_results.json", {"results": [], "args": {"which": "show"}})
    assert develop._run_errors(tmp_path, _manifest(), "m", SHOW_FAIL_STDERR) == []


def test_run_errors_fall_back_when_the_node_left_the_manifest(tmp_path: Path) -> None:
    _write_json(tmp_path / "run_results.json", COMPILE_FAIL_RUN_RESULTS)
    errors = develop._run_errors(tmp_path, {}, "selected_node", COMPILE_FAIL_STDERR)
    assert errors[0]["node"] == "selected_node"


def test_stderr_error_lines_become_structured_errors() -> None:
    errors = develop._stderr_errors(SHOW_FAIL_STDERR, "missing_rel")
    assert errors == [
        {
            "node": "missing_rel",
            "message": (
                "[Generic (dbt1000)]: Internal: Catalog Error: Table with name "
                "table_that_was_never_built does not exist!"
            ),
        }
    ]


def test_stderr_without_error_lines_falls_back_to_a_tail() -> None:
    stderr = "\n".join(f"line {n}" for n in range(12))
    errors = develop._stderr_errors(stderr, "my_model")
    assert len(errors) == 1
    assert errors[0]["node"] == "my_model"
    assert errors[0]["message"].splitlines() == [f"line {n}" for n in range(4, 12)]


def test_every_stderr_error_line_is_reported() -> None:
    stderr = "[error] first problem\ncontext\n[error] second problem\n"
    assert [e["message"] for e in develop._stderr_errors(stderr, "m")] == ["first problem", "second problem"]


# --- freshness adapter -------------------------------------------------------


def test_freshness_results_come_from_sources_json_with_lowercased_statuses(tmp_path: Path) -> None:
    _write_json(tmp_path / "sources.json", SOURCES_JSON)
    results = develop.adapt_freshness(tmp_path, _manifest())
    assert results == [
        {"source": "events_src", "status": "pass"},
        {"source": "events_src", "status": "warn"},
        {"source": "events_src", "status": "error"},
    ]


def test_freshness_falls_back_to_run_results_results(tmp_path: Path) -> None:
    _write_json(tmp_path / "run_results.json", {"results": SOURCES_JSON["results"]})
    results = develop.adapt_freshness(tmp_path, _manifest())
    assert [r["status"] for r in results] == ["pass", "warn", "error"]


def test_freshness_unknown_status_surfaces_as_error(tmp_path: Path) -> None:
    _write_json(tmp_path / "sources.json", {"results": [{"unique_id": "source.p.s.t", "status": "Skipped"}]})
    assert develop.adapt_freshness(tmp_path, {}) == [{"source": "s", "status": "error"}]


def test_freshness_error_lines_map_unique_ids_to_source_table_names(tmp_path: Path) -> None:
    results = develop.adapt_freshness(tmp_path, _manifest())  # no files: empty results
    errors = develop._freshness_errors(results, _manifest(), FRESHNESS_STDERR, None)
    assert errors == [
        {
            "node": "stale_events",
            "message": "[StaleSource (dbt1063)]: Stale source source.offtake_sample.events_src.stale_events",
        }
    ]


def test_freshness_without_error_lines_reports_the_error_results(tmp_path: Path) -> None:
    results = [{"source": "events_src", "status": "error"}]
    errors = develop._freshness_errors(results, _manifest(), "", None)
    assert errors == [{"node": "events_src", "message": "source freshness reported an error status"}]


def test_freshness_bare_failure_falls_back_to_stderr_tail(tmp_path: Path) -> None:
    stderr = "[warning] nothing\nboom line"
    errors = develop._freshness_errors([], _manifest(), stderr, "raw_events")
    assert errors == [{"node": "raw_events", "message": stderr}]  # tail fallback carries it verbatim


# --- compiled-SQL adapter ----------------------------------------------------


def test_compiled_sql_prefers_manifest_compiled_code(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest["nodes"]["model.offtake_sample.my_first_dbt_model"]["compiled_code"] = "select 1 as id"
    assert develop._compiled_sql(tmp_path, manifest, "my_first_dbt_model") == "select 1 as id"


def test_compiled_sql_accepts_the_legacy_compiled_sql_key(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest["nodes"]["model.offtake_sample.my_first_dbt_model"]["compiled_sql"] = "select 2"
    assert develop._compiled_sql(tmp_path, manifest, "my_first_dbt_model") == "select 2"


def test_compiled_sql_falls_back_to_the_target_compiled_layout(tmp_path: Path) -> None:
    # Observed: <target-path>/compiled/<project_name>/<original_file_path>
    compiled = tmp_path / "compiled" / "offtake_sample" / "models" / "example" / "my_first_dbt_model.sql"
    compiled.parent.mkdir(parents=True)
    compiled.write_text("select 3 as id", encoding="utf-8")
    assert develop._compiled_sql(tmp_path, _manifest(), "my_first_dbt_model") == "select 3 as id"


def test_compiled_sql_is_none_when_nothing_was_written(tmp_path: Path) -> None:
    assert develop._compiled_sql(tmp_path, _manifest(), "my_first_dbt_model") is None


# --- 1 MiB response byte cap -------------------------------------------------


def _preview_payload(rows: list[dict]) -> dict:
    return {
        "ok": True,
        "select": "wide_model",
        "node": "wide_model",
        "environment": "dev-alice",
        "rows": rows,
        "row_count": len(rows),
        "limit": 1000,
        "truncated": False,
        "duration_seconds": 1.234,
    }


def _size(payload: dict) -> int:
    return len(json.dumps(payload).encode("utf-8"))


def test_byte_cap_drops_tail_rows_until_the_payload_fits() -> None:
    rows = [{"id": n, "blob": "x" * 5000} for n in range(400)]  # ~2 MB unbounded
    payload = develop._cap_rows(_preview_payload(rows))
    assert _size(payload) <= develop.MAX_RESPONSE_BYTES
    assert payload["truncated"] is True
    assert payload["row_count"] == len(payload["rows"]) < 400
    assert payload["rows"][0]["id"] == 0  # head rows survive; the tail was dropped
    assert payload["duration_seconds"] == 1.234  # untouched metadata


def test_byte_cap_leaves_a_small_payload_alone() -> None:
    rows = [{"id": n} for n in range(50)]
    payload = develop._cap_rows(_preview_payload(rows))
    assert payload["truncated"] is False
    assert payload["row_count"] == 50
    assert payload["rows"] == rows


def test_byte_cap_with_no_rows_still_reports_cleanly() -> None:
    payload = develop._cap_rows(_preview_payload([]))
    assert payload["truncated"] is False
    assert payload["row_count"] == 0
