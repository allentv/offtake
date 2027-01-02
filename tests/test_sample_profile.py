"""Sample profile rendering under the warehouse-type switch (warehouse-config D1/D2).

dbt-oss 2.0.15 parses `profiles.yml` as YAML FIRST, then renders `{{ }}`
inside the loaded string values — never `{% %}` statements. These tests mirror
that order exactly: `yaml.safe_load` the raw file, then evaluate every string
value, so a statement tag (invalid YAML) or an unquoted expression fails here
the same way it fails in dbt. Rendering is hermetic: no dbt, no network.
"""

import os
import re
from pathlib import Path

import pytest
import yaml

from offtake.profiles import (
    DEV_PATH_ENV,
    DEV_SCHEMA_ENV,
    DEV_USER_ENV,
    DUCKDB_PATH_ENV,
)

PROFILE = Path(__file__).resolve().parents[1] / "examples" / "sample_project" / "profiles.yml"

WAREHOUSE_TYPE_ENV = "OFFTAKE_WAREHOUSE_TYPE"
DB_VARS = (
    "OFFTAKE_DB_HOST",
    "OFFTAKE_DB_PORT",
    "OFFTAKE_DB_NAME",
    "OFFTAKE_DB_USER",
    "OFFTAKE_DB_PASSWORD",
    "OFFTAKE_DB_SSLMODE",
    "OFFTAKE_DB_TOKEN",
    "OFFTAKE_DB_HTTP_PATH",
    "OFFTAKE_DB_PROJECT",
    "OFFTAKE_DB_DATASET",
    "OFFTAKE_DB_KEYFILE",
    "OFFTAKE_DB_ACCOUNT",
    "OFFTAKE_DB_WAREHOUSE",
    "OFFTAKE_DB_ROLE",
)
CI_SCHEMA_ENV = "OFFTAKE_CI_SCHEMA"

_FULL_POSTGRES = {
    "OFFTAKE_DB_HOST": "db.internal",
    "OFFTAKE_DB_NAME": "analytics",
    "OFFTAKE_DB_USER": "bt",
    "OFFTAKE_DB_PASSWORD": "s3cret",
}
_FULL_DATABRICKS = {
    "OFFTAKE_DB_HOST": "dbc-abc.databricks.com",
    "OFFTAKE_DB_NAME": "analytics",
    "OFFTAKE_DB_TOKEN": "dapi0000-1111",
    "OFFTAKE_DB_HTTP_PATH": "/sql/1.0/warehouses/abc123",
}
_POSTGRES_FIELDS = ("port", "dbname", "user", "password", "sslmode")
_DATABRICKS_FIELDS = ("catalog", "token", "http_path")
_BIGQUERY_FIELDS = ("method", "project", "keyfile")  # dataset rides `schema` (dbt1005)
_SNOWFLAKE_FIELDS = ("account", "warehouse", "role")  # database rides `dbname` (dbt1005)
_INERT_FIELDS = (
    "host",
    "port",
    "dbname",
    "user",
    "password",
    "sslmode",
    *_DATABRICKS_FIELDS,
    *_BIGQUERY_FIELDS,
    *_SNOWFLAKE_FIELDS,
)


class MissingEnvVar(Exception):
    """mimics dbt's env_var failure: names the missing variable."""


def _env(name: str, *fallback: str) -> str:
    if name in os.environ:
        return os.environ[name]
    if fallback:
        return fallback[0]
    raise MissingEnvVar(f"environment variable {name!r} not found")


def _render_value(value):
    if isinstance(value, dict):
        return {k: _render_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_value(v) for v in value]
    if not isinstance(value, str):
        return value

    def substitute(match: re.Match) -> str:
        # The expression grammar is Python-compatible (env_var calls, ==/!=,
        # inline if/else); `env_var(` is rebound to the hermetic evaluator and
        # no builtins are exposed.
        expr = re.sub(r"\benv_var\(", "_env(", match.group(1).strip())
        return str(eval(expr, {"__builtins__": {}}, {"_env": _env}))

    return re.sub(r"\{\{(.*?)\}\}", substitute, value, flags=re.DOTALL)


def render_profile() -> dict:
    """The profile dbt would use: YAML-parse raw, then render values (dbt-oss order)."""
    raw = yaml.safe_load(PROFILE.read_text())
    return _render_value(raw)


@pytest.fixture(autouse=True)
def _clean_warehouse_env(monkeypatch):
    for var in (WAREHOUSE_TYPE_ENV, *DB_VARS, DEV_USER_ENV, DEV_PATH_ENV, DEV_SCHEMA_ENV, DUCKDB_PATH_ENV, CI_SCHEMA_ENV):
        monkeypatch.delenv(var, raising=False)


# --- default: DuckDB, no connection value required (spec scenario 1) -------


def test_default_targets_duckdb_without_any_connection_env():
    profile = render_profile()  # must not raise: no OFFTAKE_DB_* set at all
    outputs = profile["offtake_sample"]["outputs"]
    dev, prod = outputs["dev"], outputs["prod"]
    assert dev["type"] == "duckdb"
    assert dev["path"] == "offtake.duckdb"
    assert dev["schema"] == "main"
    assert prod["type"] == "duckdb"
    assert prod["path"] == "offtake.duckdb"
    assert prod["schema"] == "main"
    # the postgres fields render inert (empty) on the default warehouse
    assert all(dev[k] == "" for k in _INERT_FIELDS)


def test_duckdb_env_chains_unchanged(monkeypatch):
    monkeypatch.setenv(DUCKDB_PATH_ENV, "/srv/wh/offtake.duckdb")
    monkeypatch.setenv(CI_SCHEMA_ENV, "offtake_ci_42")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["path"] == "/srv/wh/offtake.duckdb"
    assert dev["schema"] == "offtake_ci_42"  # CI schema rides the dev output
    monkeypatch.setenv(DEV_PATH_ENV, "/srv/wh/dev/allen.duckdb")
    monkeypatch.setenv(DEV_SCHEMA_ENV, "dbt_allen")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["path"] == "/srv/wh/dev/allen.duckdb"
    assert dev["schema"] == "dbt_allen"


# --- postgres selected by environment (spec scenario 2) --------------------


def test_postgres_selected_renders_connection_for_dev_and_prod(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "postgres")
    for key, value in _FULL_POSTGRES.items():
        monkeypatch.setenv(key, value)
    outputs = render_profile()["offtake_sample"]["outputs"]
    for name in ("dev", "prod"):
        out = outputs[name]
        assert out["type"] == "postgres"
        assert out["host"] == "db.internal"
        assert out["dbname"] == "analytics"
        assert out["user"] == "bt"
        assert out["password"] == "s3cret"
        assert out["port"] == "5432"  # D1 defaults
        assert out["sslmode"] == "prefer"
        assert out["path"] == ""  # server warehouse: schema-only, no backing file


def test_postgres_port_and_sslmode_env_override(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "postgres")
    for key, value in _FULL_POSTGRES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OFFTAKE_DB_PORT", "6543")
    monkeypatch.setenv("OFFTAKE_DB_SSLMODE", "verify-full")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["port"] == "6543"
    assert dev["sslmode"] == "verify-full"


# --- incomplete server config fails early, naming the variable (scenario 3) -


@pytest.mark.parametrize("missing", ["OFFTAKE_DB_HOST", "OFFTAKE_DB_NAME", "OFFTAKE_DB_USER", "OFFTAKE_DB_PASSWORD"])
def test_postgres_missing_required_variable_names_it(monkeypatch, missing):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "postgres")
    for key, value in _FULL_POSTGRES.items():
        if key != missing:
            monkeypatch.setenv(key, value)
    with pytest.raises(MissingEnvVar, match=missing):
        render_profile()


def test_duckdb_never_requires_connection_vars_even_when_partial(monkeypatch):
    # type unset: a stray OFFTAKE_DB_HOST must not pull in the others
    monkeypatch.setenv("OFFTAKE_DB_HOST", "db.internal")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["type"] == "duckdb"
    assert dev["dbname"] == ""


# --- unknown type passes through for dbt's adapter check to reject ---------


def test_unknown_type_reaches_dbt_unchanged(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "oracle")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["type"] == "oracle"  # dbt rejects it (dbt1005) before a build


# --- dev isolation on a server warehouse (dev-isolation delta) -------------


def test_dev_identity_isolates_by_schema_only_on_postgres(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "postgres")
    for key, value in _FULL_POSTGRES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    monkeypatch.setenv(DEV_PATH_ENV, "/srv/wh/dev/allen.duckdb")  # CLI-derived, must not leak
    monkeypatch.setenv(DEV_SCHEMA_ENV, "dbt_allen")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["schema"] == "dbt_allen"
    assert dev["path"] == ""


# --- databricks selected by environment (add-databricks-warehouse D1) ------


def _select_databricks(monkeypatch, **overrides: str) -> None:
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "databricks")
    for key, value in {**_FULL_DATABRICKS, **overrides}.items():
        monkeypatch.setenv(key, value)


def test_databricks_selected_renders_connection_for_dev_and_prod(monkeypatch):
    _select_databricks(monkeypatch)
    outputs = render_profile()["offtake_sample"]["outputs"]
    for name in ("dev", "prod"):
        out = outputs[name]
        assert out["type"] == "databricks"
        assert out["host"] == "dbc-abc.databricks.com"
        assert out["catalog"] == "analytics"
        assert out["token"] == "dapi0000-1111"
        assert out["http_path"] == "/sql/1.0/warehouses/abc123"
        assert out["path"] == ""  # server warehouse: schema-only, no backing file
        # the postgres fields render inert on databricks, and vice versa
        assert all(out[k] == "" for k in _POSTGRES_FIELDS)


def test_postgres_fields_render_inert_on_databricks_and_back(monkeypatch):
    _select_databricks(monkeypatch)
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["port"] == ""
    assert dev["user"] == ""
    for key, value in _FULL_POSTGRES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "postgres")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert all(dev[k] == "" for k in _DATABRICKS_FIELDS)  # no token/catalog leak


@pytest.mark.parametrize("missing", list(_FULL_DATABRICKS))
def test_databricks_missing_required_variable_names_it(monkeypatch, missing):
    _select_databricks(monkeypatch)
    monkeypatch.delenv(missing)
    with pytest.raises(MissingEnvVar, match=missing):
        render_profile()


def test_dev_identity_isolates_by_schema_only_on_databricks(monkeypatch):
    _select_databricks(monkeypatch)
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    monkeypatch.setenv(DEV_PATH_ENV, "/srv/wh/dev/allen.duckdb")  # CLI-derived, must not leak
    monkeypatch.setenv(DEV_SCHEMA_ENV, "dbt_allen")
    dev = render_profile()["offtake_sample"]["outputs"]["dev"]
    assert dev["schema"] == "dbt_allen"
    assert dev["path"] == ""


def test_stray_dev_path_never_leaks_into_databricks(monkeypatch):
    # `path` gates on == 'duckdb', so a leftover DEV_PATH must stay empty
    _select_databricks(monkeypatch)
    monkeypatch.setenv(DEV_PATH_ENV, "/srv/wh/dev/allen.duckdb")
    for name in ("dev", "prod"):
        assert render_profile()["offtake_sample"]["outputs"][name]["path"] == ""


# --- redshift / bigquery / snowflake (add-multi-warehouse-selection D1/D7) -


_FULL_REDSHIFT = _FULL_POSTGRES  # redshift reuses the shared connection vars
_FULL_BIGQUERY = {
    "OFFTAKE_DB_PROJECT": "gcp-proj",
    "OFFTAKE_DB_DATASET": "analytics",
    "OFFTAKE_DB_KEYFILE": "/workspace/secrets/bigquery-key.json",
}
_FULL_SNOWFLAKE = {
    "OFFTAKE_DB_ACCOUNT": "xy12345.us-east-1",
    "OFFTAKE_DB_WAREHOUSE": "COMPUTE_WH",
    "OFFTAKE_DB_NAME": "analytics",
    "OFFTAKE_DB_USER": "bt",
    "OFFTAKE_DB_PASSWORD": "s3cret",
}


def _select(monkeypatch, kind: str, **overrides: str) -> None:
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, kind)
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)


def test_redshift_selected_renders_connection_for_dev_and_prod(monkeypatch):
    _select(monkeypatch, "redshift", **_FULL_REDSHIFT)
    outputs = render_profile()["offtake_sample"]["outputs"]
    for out in (outputs["dev"], outputs["prod"]):
        assert out["type"] == "redshift"
        assert out["host"] == "db.internal"
        assert out["port"] == "5432"
        assert out["dbname"] == "analytics"
        assert out["user"] == "bt"
        assert out["password"] == "s3cret"
        assert out["sslmode"] == "prefer"
        assert out["path"] == ""  # server warehouse: no backing file
        assert all(
            out[k] == ""
            for k in (*_DATABRICKS_FIELDS, *_BIGQUERY_FIELDS, *_SNOWFLAKE_FIELDS)
        )


def test_bigquery_selected_renders_connection_for_dev_and_prod(monkeypatch):
    _select(monkeypatch, "bigquery", **_FULL_BIGQUERY)
    outputs = render_profile()["offtake_sample"]["outputs"]
    for out in (outputs["dev"], outputs["prod"]):
        assert out["type"] == "bigquery"
        assert out["method"] == "service-account"
        assert out["project"] == "gcp-proj"
        assert out["keyfile"] == "/workspace/secrets/bigquery-key.json"
        # dbt normalizes `dataset` into `schema` (dbt1005 if both) — the
        # template renders the dataset selector as `schema`, never as a key
        assert out["schema"] == "analytics"
        assert "dataset" not in out
        assert out["path"] == ""  # server warehouse: no backing file
        assert all(
            out[k] == ""
            for k in ("host", *_POSTGRES_FIELDS, *_DATABRICKS_FIELDS, *_SNOWFLAKE_FIELDS)
        )


def test_snowflake_selected_renders_connection_for_dev_and_prod(monkeypatch):
    _select(monkeypatch, "snowflake", **_FULL_SNOWFLAKE)
    outputs = render_profile()["offtake_sample"]["outputs"]
    for out in (outputs["dev"], outputs["prod"]):
        assert out["type"] == "snowflake"
        assert out["account"] == "xy12345.us-east-1"
        assert out["warehouse"] == "COMPUTE_WH"
        # dbt normalizes `dbname` into `database` for snowflake (dbt1005 if
        # a separate `database` key existed) — the selector rides dbname
        assert out["dbname"] == "analytics"
        assert "database" not in out
        assert out["user"] == "bt"
        assert out["password"] == "s3cret"
        assert out["role"] == ""  # optional: inert when unset
        assert out["path"] == ""  # server warehouse: no backing file
        # user/password are shared with snowflake (live above); the rest inert
        assert all(
            out[k] == ""
            for k in ("host", "port", "sslmode", *_DATABRICKS_FIELDS, *_BIGQUERY_FIELDS)
        )


def test_snowflake_role_renders_only_when_set(monkeypatch):
    _select(monkeypatch, "snowflake", **_FULL_SNOWFLAKE, **{"OFFTAKE_DB_ROLE": "ANALYST"})
    assert render_profile()["offtake_sample"]["outputs"]["dev"]["role"] == "ANALYST"
    # and the role never leaks onto another type's output
    _select(monkeypatch, "postgres", **_FULL_POSTGRES)
    assert render_profile()["offtake_sample"]["outputs"]["dev"]["role"] == ""


@pytest.mark.parametrize("missing", list(_FULL_BIGQUERY))
def test_bigquery_missing_required_variable_names_it(monkeypatch, missing):
    _select(monkeypatch, "bigquery", **_FULL_BIGQUERY)
    monkeypatch.delenv(missing)
    with pytest.raises(MissingEnvVar, match=missing):
        render_profile()


@pytest.mark.parametrize("missing", list(_FULL_POSTGRES))
def test_redshift_missing_required_variable_names_it(monkeypatch, missing):
    _select(monkeypatch, "redshift", **_FULL_REDSHIFT)
    monkeypatch.delenv(missing)
    with pytest.raises(MissingEnvVar, match=missing):
        render_profile()


@pytest.mark.parametrize("missing", list(_FULL_SNOWFLAKE))
def test_snowflake_missing_required_variable_names_it(monkeypatch, missing):
    _select(monkeypatch, "snowflake", **_FULL_SNOWFLAKE)
    monkeypatch.delenv(missing)
    with pytest.raises(MissingEnvVar, match=missing):
        render_profile()
