"""Per-environment artifact store (MVP-SCOPE D7).

Artifacts (manifest.json, run_results.json) are the integration currency:
state comparisons, slim CI, and docs generation all read them. Layout:

    <root>/<project>/<env>/manifest.json
    <root>/<project>/<env>/run_results.json

``root`` is ``$OFFTAKE_ARTIFACTS_ROOT`` (default: ``volumes/artifacts``).
"""

from __future__ import annotations

import os
from pathlib import Path

ARTIFACTS_ROOT_ENV = "OFFTAKE_ARTIFACTS_ROOT"
DEFAULT_ARTIFACTS_ROOT = "volumes/artifacts"


def artifacts_root() -> Path:
    return Path(os.environ.get(ARTIFACTS_ROOT_ENV, DEFAULT_ARTIFACTS_ROOT))


def artifact_dir(root: Path, project: str, env: str) -> Path:
    return root / project / env


def manifest_path(root: Path, project: str, env: str) -> Path:
    return artifact_dir(root, project, env) / "manifest.json"


def run_results_path(root: Path, project: str, env: str) -> Path:
    return artifact_dir(root, project, env) / "run_results.json"
