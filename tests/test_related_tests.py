"""Selection rule for the scoped pre-commit pytest stage.

Drives `.githooks/related-tests.sh` (openspec/changes/scope-precommit-tests
design D1/D3) as a subprocess over path lists and pins the observable
contract: group-key selection, direct test selection, every full-suite
fail-safe trigger, and the empty-result skip. Expectations are concrete
file lists, never a re-implementation of the rule.
"""

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / ".githooks" / "related-tests.sh"


def select(*paths: str) -> list[str]:
    """Run the helper over `paths` and return its selected lines."""
    result = subprocess.run(
        ["sh", str(HELPER)],
        input="".join(f"{p}\n" for p in paths),
        capture_output=True,
        text=True,
        cwd=REPO,
        check=True,
    )
    return result.stdout.splitlines()


def test_first_segment_key_selects_the_module_group() -> None:
    # audit_store.py -> key "audit": the audit tests, by concrete name
    assert select("src/offtake/audit_store.py") == [
        "tests/test_audit.py",
        "tests/test_audit_migration.py",
        "tests/test_audit_two_process.py",
        "tests/test_webapi_audit.py",
    ]


def test_subpkg_key_selects_the_subpackage_group() -> None:
    chosen = select("src/offtake/webapi/models.py")
    assert "tests/test_webapi.py" in chosen
    assert "tests/test_webapi_auth.py" in chosen
    assert "tests/test_audit.py" not in chosen
    assert all(name.startswith("tests/test_webapi") for name in chosen)


def test_subpkg_key_falls_back_to_the_stem_segment() -> None:
    # orchestrators/ matches no test name -> first segment of airflow_api
    chosen = select("src/offtake/orchestrators/airflow_api.py")
    assert chosen == [
        "tests/test_airflow_adapter.py",
        "tests/test_airflow_apply.py",
        "tests/test_airflow_gate.py",
        "tests/test_airflow_logs.py",
    ]


def test_top_level_module_maps_to_its_own_test() -> None:
    assert select("src/offtake/documents.py") == ["tests/test_documents.py"]


def test_changed_test_files_are_selected_directly() -> None:
    assert select("tests/test_jobspec.py") == ["tests/test_jobspec.py"]


def test_a_deleted_test_file_is_not_selected() -> None:
    assert select("tests/test_gone.py") == []


def test_unrelated_files_select_nothing() -> None:
    assert select("docs/install.md", "charts/offtake/Chart.yaml", "web/src/app/App.tsx") == []


def test_empty_input_selects_nothing() -> None:
    assert select() == []


def test_full_suite_fallbacks() -> None:
    cases = [
        ("src/offtake/oidc.py", "zero-match key"),
        ("tests/conftest.py", "shared conftest"),
        ("tests/mcp_support.py", "shared helper"),
        ("pyproject.toml", "pytest configuration"),
        ("src/offtake/__init__.py", "package import surface"),
        ("src/offtake/webapi/__init__.py", "subpackage import surface"),
        ("src/offtake/schemas/audit-event.v1.json", "non-Python source file"),
    ]
    for path, why in cases:
        assert select(path) == ["FULL"], f"{path} ({why}) must run the full suite"


def test_uncertain_file_wins_over_narrow_ones() -> None:
    # A full-suite trigger in the same commit poisons the whole selection.
    assert select("docs/install.md", "tests/conftest.py", "src/offtake/documents.py") == ["FULL"]
