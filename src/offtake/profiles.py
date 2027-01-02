"""profiles.yml rendering.

A target is a named dict rendered into the profile, keyed by ``target``
name. The warehouse it builds against is selected by ``OFFTAKE_WAREHOUSE_TYPE``
(default ``duckdb``; ``postgres`` proven — warehouse-config D1): DuckDB keeps
its file-backed outputs, a server warehouse renders connection fields only and
fails early naming any missing ``OFFTAKE_DB_*`` variable (D2).

Dev isolation (design D1): an explicit identity in ``OFFTAKE_DEV_USER``
renders a personal workspace — schema ``dbt_<user>`` always, plus its own file
``<warehouse root>/dev/<user>.duckdb`` for DuckDB (one-writer per file, so a
file-backed warehouse isolates with a file, not just a schema); a server
warehouse isolates through the schema over the shared connection (no backing
file). :func:`render_target` is the single chokepoint: with a dev identity
present it can only ever produce the dev workspace — every other target
raises, so the prod path is structurally unreachable for a dev-identified run.
Unset/empty identity renders exactly the non-personal target.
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

WAREHOUSE_TYPE_ENV = "OFFTAKE_WAREHOUSE_TYPE"  # warehouse switch (warehouse-config D1)
DUCKDB_TYPE = "duckdb"
POSTGRES_TYPE = "postgres"
DATABRICKS_TYPE = "databricks"
BIGQUERY_TYPE = "bigquery"
REDSHIFT_TYPE = "redshift"
SNOWFLAKE_TYPE = "snowflake"
WAREHOUSE_TYPES = (DUCKDB_TYPE, POSTGRES_TYPE, DATABRICKS_TYPE, BIGQUERY_TYPE, REDSHIFT_TYPE, SNOWFLAKE_TYPE)
SERVER_WAREHOUSE_TYPES = (POSTGRES_TYPE, DATABRICKS_TYPE, BIGQUERY_TYPE, REDSHIFT_TYPE, SNOWFLAKE_TYPE)
DB_HOST_ENV = "OFFTAKE_DB_HOST"  # server-warehouse connection contract (D1): required below
DB_PORT_ENV = "OFFTAKE_DB_PORT"
DB_NAME_ENV = "OFFTAKE_DB_NAME"
DB_USER_ENV = "OFFTAKE_DB_USER"
DB_PASSWORD_ENV = "OFFTAKE_DB_PASSWORD"
DB_SSLMODE_ENV = "OFFTAKE_DB_SSLMODE"
DB_TOKEN_ENV = "OFFTAKE_DB_TOKEN"  # databricks PAT auth (add-databricks-warehouse D1)
DB_HTTP_PATH_ENV = "OFFTAKE_DB_HTTP_PATH"
DB_PROJECT_ENV = "OFFTAKE_DB_PROJECT"  # bigquery GCP project (multi-warehouse D1)
DB_DATASET_ENV = "OFFTAKE_DB_DATASET"
DB_KEYFILE_ENV = "OFFTAKE_DB_KEYFILE"  # service-account JSON path inside the container (D6)
DB_ACCOUNT_ENV = "OFFTAKE_DB_ACCOUNT"  # snowflake account (multi-warehouse D1)
DB_WAREHOUSE_ENV = "OFFTAKE_DB_WAREHOUSE"
DB_ROLE_ENV = "OFFTAKE_DB_ROLE"  # snowflake role (optional)
REQUIRED_DB_ENV = (DB_HOST_ENV, DB_NAME_ENV, DB_USER_ENV, DB_PASSWORD_ENV)
REQUIRED_DATABRICKS_ENV = (DB_HOST_ENV, DB_NAME_ENV, DB_TOKEN_ENV, DB_HTTP_PATH_ENV)
REQUIRED_BIGQUERY_ENV = (DB_PROJECT_ENV, DB_DATASET_ENV, DB_KEYFILE_ENV)
REQUIRED_SNOWFLAKE_ENV = (DB_ACCOUNT_ENV, DB_WAREHOUSE_ENV, DB_NAME_ENV, DB_USER_ENV, DB_PASSWORD_ENV)
DEFAULT_DB_PORT = "5432"
DEFAULT_DB_SSLMODE = "prefer"

DEV_TARGET = "dev"
PROD_TARGET = "prod"
DEV_SCHEMA_PREFIX = "dbt_"
DEV_SUBDIR = "dev"


class ProfileError(ValueError):
    """A target/workspace cannot be rendered for the current identity."""


def duckdb_output(path: str = DEFAULT_DUCKDB_PATH) -> dict:
    return {"type": DUCKDB_TYPE, "path": path}


def warehouse_type() -> str:
    """The selected warehouse: env, default DuckDB — or a config error.

    Unset selects ``duckdb``; any value outside :data:`WAREHOUSE_TYPES` (an
    empty value included — dbt's ``env_var`` treats a set variable as present)
    raises :class:`ProfileError` naming the variable and value, before any
    build.
    """
    selected = os.environ.get(WAREHOUSE_TYPE_ENV, DUCKDB_TYPE)
    if selected not in WAREHOUSE_TYPES:
        expected = " or ".join(repr(t) for t in WAREHOUSE_TYPES)
        raise ProfileError(f"unknown {WAREHOUSE_TYPE_ENV}={selected!r}: expected {expected}")
    return selected


def postgres_output() -> dict:
    """The connection-only Postgres output: no ``path``, no schema (D1/D3).

    ``OFFTAKE_DB_HOST/NAME/USER/PASSWORD`` are required — the error names
    every missing one; ``PORT``/``SSLMODE`` default.
    """
    missing = [name for name in REQUIRED_DB_ENV if not os.environ.get(name, "").strip()]
    if missing:
        raise ProfileError(f"postgres warehouse requires {', '.join(missing)} to be set")
    return {
        "type": POSTGRES_TYPE,
        "host": os.environ[DB_HOST_ENV],
        "port": os.environ.get(DB_PORT_ENV, DEFAULT_DB_PORT),
        "dbname": os.environ[DB_NAME_ENV],
        "user": os.environ[DB_USER_ENV],
        "password": os.environ[DB_PASSWORD_ENV],
        "sslmode": os.environ.get(DB_SSLMODE_ENV, DEFAULT_DB_SSLMODE),
    }


def is_server_warehouse() -> bool:
    """True when the selected warehouse is a server — no backing file (D2)."""
    return warehouse_type() in SERVER_WAREHOUSE_TYPES


def databricks_output() -> dict:
    """The connection-only Databricks output: no ``path``, no schema (D1/D3).

    ``OFFTAKE_DB_HOST``/``NAME``/``TOKEN``/``HTTP_PATH`` are required — the
    error names every missing one. ``NAME`` maps to the profile's ``catalog``
    (dbt's database-equivalent); there are no defaults to fall back on.
    """
    missing = [name for name in REQUIRED_DATABRICKS_ENV if not os.environ.get(name, "").strip()]
    if missing:
        raise ProfileError(f"databricks warehouse requires {', '.join(missing)} to be set")
    return {
        "type": DATABRICKS_TYPE,
        "host": os.environ[DB_HOST_ENV],
        "catalog": os.environ[DB_NAME_ENV],
        "token": os.environ[DB_TOKEN_ENV],
        "http_path": os.environ[DB_HTTP_PATH_ENV],
    }


def bigquery_output() -> dict:
    """The connection-only BigQuery output: service-account method fixed (D3).

    ``OFFTAKE_DB_PROJECT``/``DATASET``/``KEYFILE`` are required — the error
    names every missing one at once. ``method`` is fixed to
    ``service-account``, so one required set per type stays exact.
    """
    missing = [name for name in REQUIRED_BIGQUERY_ENV if not os.environ.get(name, "").strip()]
    if missing:
        raise ProfileError(f"bigquery warehouse requires {', '.join(missing)} to be set")
    return {
        "type": BIGQUERY_TYPE,
        "method": "service-account",
        "project": os.environ[DB_PROJECT_ENV],
        "dataset": os.environ[DB_DATASET_ENV],
        "keyfile": os.environ[DB_KEYFILE_ENV],
    }


def redshift_output() -> dict:
    """The connection-only Redshift output: the shared server contract (D1).

    Same required set and defaults as Postgres — ``HOST``/``NAME``/``USER``/
    ``PASSWORD`` required (the error names every missing one), ``PORT``/
    ``SSLMODE`` default.
    """
    missing = [name for name in REQUIRED_DB_ENV if not os.environ.get(name, "").strip()]
    if missing:
        raise ProfileError(f"redshift warehouse requires {', '.join(missing)} to be set")
    return {
        "type": REDSHIFT_TYPE,
        "host": os.environ[DB_HOST_ENV],
        "port": os.environ.get(DB_PORT_ENV, DEFAULT_DB_PORT),
        "dbname": os.environ[DB_NAME_ENV],
        "user": os.environ[DB_USER_ENV],
        "password": os.environ[DB_PASSWORD_ENV],
        "sslmode": os.environ.get(DB_SSLMODE_ENV, DEFAULT_DB_SSLMODE),
    }


def snowflake_output() -> dict:
    """The connection-only Snowflake output: no ``path``, no schema (D1/D3).

    ``OFFTAKE_DB_ACCOUNT``/``WAREHOUSE``/``NAME``/``USER``/``PASSWORD`` are
    required — the error names every missing one; ``ROLE`` renders only when
    set, and ``NAME`` maps to the profile's ``database``.
    """
    missing = [name for name in REQUIRED_SNOWFLAKE_ENV if not os.environ.get(name, "").strip()]
    if missing:
        raise ProfileError(f"snowflake warehouse requires {', '.join(missing)} to be set")
    output = {
        "type": SNOWFLAKE_TYPE,
        "account": os.environ[DB_ACCOUNT_ENV],
        "warehouse": os.environ[DB_WAREHOUSE_ENV],
        "database": os.environ[DB_NAME_ENV],
        "user": os.environ[DB_USER_ENV],
        "password": os.environ[DB_PASSWORD_ENV],
    }
    role = os.environ.get(DB_ROLE_ENV, "").strip()
    if role:
        output["role"] = role
    return output


def server_output() -> dict:
    """The active server warehouse's connection output (type → builder, D2)."""
    builders = {
        POSTGRES_TYPE: postgres_output,
        DATABRICKS_TYPE: databricks_output,
        BIGQUERY_TYPE: bigquery_output,
        REDSHIFT_TYPE: redshift_output,
        SNOWFLAKE_TYPE: snowflake_output,
    }
    return builders[warehouse_type()]()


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
    """Directory holding the shared DuckDB file (env, then default).

    Empty for server warehouses: there is no file to own (D3).
    """
    if is_server_warehouse():
        return ""
    resolved = path or os.environ.get(DUCKDB_PATH_ENV) or DEFAULT_DUCKDB_PATH
    return os.path.dirname(resolved)


def dev_workspace(user: str, path: str | None = None) -> dict:
    """The dev-identified output: personal schema always, own file for DuckDB."""
    ident = sanitize_identifier(user)
    if is_server_warehouse():
        return {**server_output(), "schema": f"{DEV_SCHEMA_PREFIX}{ident}"}
    root = warehouse_root(path)
    location = f"{root}/{DEV_SUBDIR}/{ident}.duckdb" if root else f"{DEV_SUBDIR}/{ident}.duckdb"
    return {"type": DUCKDB_TYPE, "path": location, "schema": f"{DEV_SCHEMA_PREFIX}{ident}"}


def render_target(
    target: str = DEV_TARGET, *, path: str | None = None, dev_user: str | None = None
) -> dict:
    """Render the warehouse output for ``target`` — the single chokepoint (D1).

    ``dev_user`` defaults to ``$OFFTAKE_DEV_USER``. No identity → today's
    rendering, byte-identical (the non-personal target; connection fields
    only on a server warehouse). With an identity, only the dev workspace
    can be produced: any other target (``prod`` included) raises
    :class:`ProfileError`, so a dev-identified run can never be pointed at
    the prod path regardless of configuration. The warehouse type is
    validated on every path.
    """
    raw = os.environ.get(DEV_USER_ENV, "") if dev_user is None else dev_user
    user = (raw or "").strip()
    if not user:
        if is_server_warehouse():
            return server_output()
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
    derived = {DEV_SCHEMA_ENV: workspace["schema"]}
    if "path" in workspace:  # server warehouses derive a schema only (D3)
        derived[DEV_PATH_ENV] = workspace["path"]
    return derived


def ensure_workspace_dir(derived: dict[str, str]) -> None:
    """Create the directory a derived dev path lives in, if this env carries one.

    Fresh checkouts have no ``<warehouse root>/dev/`` yet and DuckDB does not
    mkdir parents — without this, the first dev-identified build fails with
    "No such file or directory". A server warehouse derives no path, so it is
    a no-op there by construction. Raises ``OSError`` on permission problems;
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
