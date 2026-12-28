"""profiles.yml rendering.

MVP ships only the DuckDB target (MVP-SCOPE D5). The seam exists so that
adding warehouse targets later (Databricks, Postgres once dbt-oss supports
it — dbt-labs/dbt#13123) is configuration, not redesign: a target is a named
dict rendered into the profile, keyed by ``target`` name.
"""

from __future__ import annotations

from pathlib import Path

import yaml

DEFAULT_DUCKDB_PATH = "volumes/warehouse/offtake.duckdb"


def duckdb_output(path: str = DEFAULT_DUCKDB_PATH) -> dict:
    return {"type": "duckdb", "path": path}


def build_profile(name: str, target: str, outputs: dict[str, dict]) -> dict:
    if target not in outputs:
        raise ValueError(f"target {target!r} not in outputs: {sorted(outputs)}")
    return {name: {"target": target, "outputs": outputs}}


def render(profile: dict) -> str:
    return yaml.safe_dump(profile, sort_keys=False)


def write_profiles(path: Path | str, profile: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(profile))
    return path
