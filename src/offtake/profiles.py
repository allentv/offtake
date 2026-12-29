"""profiles.yml rendering.

MVP ships only the DuckDB target (MVP-SCOPE D5). The seam exists so that
adding warehouse targets later (Databricks, Postgres once dbt-oss supports
it — dbt-labs/dbt#13123) is configuration, not redesign: a target is a named
dict rendered into the profile, keyed by ``target`` name.

Dev isolation (design D1): an explicit identity in ``OFFTAKE_DEV_USER``
renders a personal workspace — schema ``dbt_<user>`` backed by its own file
``<warehouse root>/dev/<user>.duckdb`` (DuckDB is one-writer per file, so
isolation needs a file, not just a schema). :func:`render_target` is the
single chokepoint: with a dev identity present it can only ever produce the
dev workspace — every other target raises, so the prod path is structurally
unreachable for a dev-identified run. Unset/empty identity renders exactly
the pre-change, non-personal target.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

DEFAULT_DUCKDB_PATH = "volumes/warehouse/offtake.duckdb"

DUCKDB_PATH_ENV = "OFFTAKE_DUCKDB_PATH"  # sample profile's DuckDB file location
DEV_USER_ENV = "OFFTAKE_DEV_USER"  # explicit developer identity
DEV_PATH_ENV = "OFFTAKE_DEV_PATH"  # derived by the CLI, read by profiles.yml
DEV_SCHEMA_ENV = "OFFTAKE_DEV_SCHEMA"  # derived by the CLI, read by profiles.yml

DEV_TARGET = "dev"
PROD_TARGET = "prod"
DEV_SCHEMA_PREFIX = "dbt_"
DEV_SUBDIR = "dev"


class ProfileError(ValueError):
    """A target/workspace cannot be rendered for the current identity."""


def duckdb_output(path: str = DEFAULT_DUCKDB_PATH) -> dict:
    return {"type": "duckdb", "path": path}


def sanitize_identifier(user: str) -> str:
    """Fold ``user`` into a safe ASCII identifier: ``[A-Za-z0-9_]`` only.

    Runs of anything else collapse to a single ``_``; edge underscores are
    stripped (``../allen`` → ``allen``, ``allen smith`` → ``allen_smith``).
    An identity with nothing usable left raises :class:`ProfileError` rather
    than silently sharing a workspace.
    """
    ident = re.sub(r"[^A-Za-z0-9_]+", "_", user.strip()).strip("_")
    if not ident:
        raise ProfileError(
            f"unusable developer identity {user!r}: expected at least one ASCII letter or digit"
        )
    return ident


def warehouse_root(path: str | None = None) -> str:
    """Directory holding the shared DuckDB file (env, then default)."""
    resolved = path or os.environ.get(DUCKDB_PATH_ENV) or DEFAULT_DUCKDB_PATH
    return os.path.dirname(resolved)


def dev_workspace(user: str, path: str | None = None) -> dict:
    """The dev-identified DuckDB output: own file under ``<root>/dev/`` + schema."""
    ident = sanitize_identifier(user)
    root = warehouse_root(path)
    location = f"{root}/{DEV_SUBDIR}/{ident}.duckdb" if root else f"{DEV_SUBDIR}/{ident}.duckdb"
    return {"type": "duckdb", "path": location, "schema": f"{DEV_SCHEMA_PREFIX}{ident}"}


def render_target(
    target: str = DEV_TARGET, *, path: str | None = None, dev_user: str | None = None
) -> dict:
    """Render the DuckDB output for ``target`` — the single chokepoint (D1).

    ``dev_user`` defaults to ``$OFFTAKE_DEV_USER``. No identity → today's
    rendering, byte-identical (the non-personal target). With an identity,
    only the dev workspace can be produced: any other target (``prod``
    included) raises :class:`ProfileError`, so a dev-identified run can never
    be pointed at the prod path regardless of configuration.
    """
    raw = os.environ.get(DEV_USER_ENV, "") if dev_user is None else dev_user
    user = (raw or "").strip()
    if not user:
        return duckdb_output(path or os.environ.get(DUCKDB_PATH_ENV) or DEFAULT_DUCKDB_PATH)
    if target != DEV_TARGET:
        raise ProfileError(
            f"dev identity {user!r} cannot render target {target!r}: "
            f"a dev-identified run is confined to its own workspace"
        )
    return dev_workspace(user, path)


def apply_dev_identity(target: str | None = None) -> dict[str, str]:
    """Derived env for the upcoming dbt subprocesses (empty without an identity).

    The CLI exports the result before invoking dbt; the sample ``profiles.yml``
    reads ``OFFTAKE_DEV_PATH``/``OFFTAKE_DEV_SCHEMA`` through its ``env_var``
    chain, so the personal workspace lands without editing tracked files.
    Raises :class:`ProfileError` when the identity cannot reach ``target``.
    """
    if not os.environ.get(DEV_USER_ENV, "").strip():
        return {}
    workspace = render_target(target or DEV_TARGET)
    return {DEV_PATH_ENV: workspace["path"], DEV_SCHEMA_ENV: workspace["schema"]}


def ensure_workspace_dir(derived: dict[str, str]) -> None:
    """Create the directory a derived dev path lives in, if this env carries one.

    Fresh checkouts have no ``<warehouse root>/dev/`` yet and DuckDB does not
    mkdir parents — without this, the first dev-identified build fails with
    "No such file or directory". Raises ``OSError`` on permission problems;
    empty derived env is a no-op.
    """
    path = derived.get(DEV_PATH_ENV)
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)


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
