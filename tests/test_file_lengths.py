"""Repo hygiene: files stay small enough to split.

Ruff has no max-file-length rule (pylint's C0302 is not implemented —
``ruff rule C0302`` errors), so the >500-lines split convention is enforced
here instead: it rides the one gate (``mise run check`` / pre-commit / CI).

Scope: every code surface agents edit — ``tests/``, ``src/`` and ``dags/``
(Python), ``web/src`` (TypeScript). A file that outgrows the budget must be
split into cohesive modules; the limit itself never moves and no path is
excluded.
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_FILE_LINES = 500

# (root relative to repo root, glob patterns)
SCOPES = (
    ("tests", ("*.py",)),
    ("src", ("*.py",)),
    ("dags", ("*.py",)),
    ("web/src", ("*.ts", "*.tsx")),
)


def _line_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for root, patterns in SCOPES:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for pattern in patterns:
            for path in base.rglob(pattern):
                if path.is_file():
                    counts[str(path.relative_to(REPO_ROOT))] = len(
                        path.read_text().splitlines()
                    )
    return counts


def test_files_stay_under_the_length_budget():
    offenders = {
        path: lines
        for path, lines in sorted(_line_counts().items())
        if lines > MAX_FILE_LINES
    }
    assert not offenders, (
        f"files exceed {MAX_FILE_LINES} lines — split them into "
        f"focused modules: {offenders}"
    )
