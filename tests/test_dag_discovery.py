"""Unit tests for the dags/offtake_jobs.py discovery module (task 3.2).

The module is loaded by file path (``dags/`` is a mount, not a package) and
its discovery/render functions are pure — no Airflow import needed.
"""

import ast
import importlib.util
from pathlib import Path

from offtake.orchestrators.airflow import DagDefinition

REPO_ROOT = Path(__file__).resolve().parents[1]
DAGS_MODULE = REPO_ROOT / "dags" / "offtake_jobs.py"

SPEC_ONE = """
version: 1
project: proj_one
jobs:
  - name: alpha
    schedule: "0 3 * * *"
    target: dev
"""

SPEC_TWO = """
version: 1
project: proj_two
jobs:
  - name: beta
    freshness: true
"""


def _load_module():
    spec = importlib.util.spec_from_file_location("offtake_dags_jobs", DAGS_MODULE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_module_parses_without_airflow():
    # The assignment's verify command, as a test: syntax only, no execution.
    ast.parse(DAGS_MODULE.read_text())


def test_two_specs_render_to_two_dag_definitions(tmp_path):
    module = _load_module()
    dir_one = tmp_path / "one"
    dir_two = tmp_path / "two"
    dir_one.mkdir()
    dir_two.mkdir()
    (dir_one / "offtake.jobs.yml").write_text(SPEC_ONE)
    (dir_two / "offtake.jobs.yml").write_text(SPEC_TWO)

    files = module.discover_spec_files([dir_one, dir_two])
    definitions = module.load_dag_definitions(files)

    assert files == [dir_one / "offtake.jobs.yml", dir_two / "offtake.jobs.yml"]
    assert [d.dag_id for d in definitions] == ["alpha", "beta"]
    assert all(isinstance(d, DagDefinition) for d in definitions)
    # Rendered through the package render functions:
    assert definitions[0].schedule == "0 3 * * *"
    assert [t.task_id for t in definitions[0].tasks] == ["build", "snapshot_run"]
    assert [t.task_id for t in definitions[1].tasks] == [
        "build",
        "freshness",
        "freshness_report",
        "snapshot_run",
    ]
    assert definitions[1].default_args["retries"] == 1


def test_discover_accepts_single_dir_and_explicit_file(tmp_path):
    module = _load_module()
    spec_file = tmp_path / "offtake.jobs.yml"
    spec_file.write_text(SPEC_ONE)

    assert module.discover_spec_files(tmp_path) == [spec_file]
    assert module.discover_spec_files(spec_file) == [spec_file]
    # De-duplicated, order preserved:
    assert module.discover_spec_files([tmp_path, spec_file]) == [spec_file]


def test_discover_skips_missing_entries(tmp_path):
    module = _load_module()
    assert module.discover_spec_files(tmp_path) == []  # dir without a spec
    assert module.discover_spec_files(tmp_path / "nope") == []  # missing entirely
