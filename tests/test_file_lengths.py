"""Repo hygiene: test files stay small enough to split.

Ruff has no max-file-length rule (pylint's C0302 is not implemented —
``ruff rule C0302`` errors), so the >500-lines split convention is enforced
here instead: it rides the one gate (``mise run check`` / pre-commit / CI).
"""

from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
MAX_TEST_FILE_LINES = 500


def test_test_files_stay_under_the_length_budget():
    offenders = {}
    for path in sorted(TESTS_DIR.glob("*.py")):
        lines = len(path.read_text().splitlines())
        if lines > MAX_TEST_FILE_LINES:
            offenders[path.name] = lines
    assert not offenders, (
        f"test files exceed {MAX_TEST_FILE_LINES} lines — split them into "
        f"focused modules: {offenders}"
    )
