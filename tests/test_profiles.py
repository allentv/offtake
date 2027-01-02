"""Dev workspace rendering in profiles.py (design D1, spec dev-isolation).

No network, no dbt: these are pure rendering tests plus env handling.
"""

import pytest

from offtake import profiles
from offtake.profiles import (
    DB_ACCOUNT_ENV,
    DB_DATASET_ENV,
    DB_HOST_ENV,
    DB_HTTP_PATH_ENV,
    DB_KEYFILE_ENV,
    DB_NAME_ENV,
    DB_PASSWORD_ENV,
    DB_PORT_ENV,
    DB_PROJECT_ENV,
    DB_ROLE_ENV,
    DB_SSLMODE_ENV,
    DB_TOKEN_ENV,
    DB_USER_ENV,
    DB_WAREHOUSE_ENV,
    DEV_PATH_ENV,
    DEV_SCHEMA_ENV,
    DEV_USER_ENV,
    DUCKDB_PATH_ENV,
    WAREHOUSE_TYPE_ENV,
    ProfileError,
    apply_dev_identity,
    duckdb_output,
    render_target,
    sanitize_identifier,
)


@pytest.fixture(autouse=True)
def _clean_dev_env(monkeypatch):
    """Tests must not see the invoking shell's identity/path/warehouse env."""
    wiped = (
        DEV_USER_ENV,
        DEV_PATH_ENV,
        DEV_SCHEMA_ENV,
        DUCKDB_PATH_ENV,
        WAREHOUSE_TYPE_ENV,
        DB_HOST_ENV,
        DB_PORT_ENV,
        DB_NAME_ENV,
        DB_USER_ENV,
        DB_PASSWORD_ENV,
        DB_SSLMODE_ENV,
        DB_TOKEN_ENV,
        DB_HTTP_PATH_ENV,
        DB_PROJECT_ENV,
        DB_DATASET_ENV,
        DB_KEYFILE_ENV,
        DB_ACCOUNT_ENV,
        DB_WAREHOUSE_ENV,
        DB_ROLE_ENV,
    )
    for var in wiped:
        monkeypatch.delenv(var, raising=False)
    yield
    for var in (DEV_PATH_ENV, DEV_SCHEMA_ENV):
        monkeypatch.delenv(var, raising=False)


# --- identity parsing ------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("allen", "allen"),
        ("../allen", "allen"),
        ("allen smith", "allen_smith"),
        ("rené2", "ren_2"),
        ("a/../b", "a_b"),
    ],
)
def test_sanitize_identifier(raw, expected):
    assert sanitize_identifier(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "../..", "…", "***"])
def test_sanitize_rejects_identity_with_nothing_usable(raw):
    with pytest.raises(ProfileError, match="unusable developer identity"):
        sanitize_identifier(raw)


# --- workspace rendering ---------------------------------------------------


def test_render_without_identity_is_byte_identical_to_current_output():
    rendered = render_target("dev")
    assert rendered == duckdb_output()
    assert "schema" not in rendered  # schema stays the profile's concern (main)
    assert profiles.render(rendered) == profiles.render(duckdb_output())


def test_render_empty_identity_is_unchanged():
    assert render_target("dev", dev_user="") == duckdb_output()
    assert render_target("dev", dev_user="   ") == duckdb_output()


def test_two_users_yield_distinct_schema_and_path():
    alice = render_target("dev", dev_user="alice")
    bob = render_target("dev", dev_user="bob")
    assert alice["schema"] == "dbt_alice"
    assert bob["schema"] == "dbt_bob"
    assert alice["path"] == "volumes/warehouse/dev/alice.duckdb"
    assert bob["path"] == "volumes/warehouse/dev/bob.duckdb"
    assert alice["path"] != bob["path"]


def test_successive_renders_are_deterministic():
    first = render_target("dev", dev_user="allen")
    second = render_target("dev", dev_user="allen")
    assert first == second


def test_workspace_follows_warehouse_root_env(monkeypatch):
    monkeypatch.setenv(DUCKDB_PATH_ENV, "/workspace/warehouse/offtake.duckdb")
    workspace = render_target("dev", dev_user="allen")
    assert workspace["path"] == "/workspace/warehouse/dev/allen.duckdb"


def test_hostile_identity_lands_in_own_workspace():
    workspace = render_target("dev", dev_user="../allen")
    assert workspace["path"].endswith("/dev/allen.duckdb")
    assert workspace["schema"] == "dbt_allen"


# --- structural guard: dev runs can never write prod -----------------------


@pytest.mark.parametrize("target", ["prod", "ci", "anything_else"])
def test_prod_path_unreachable_with_dev_identity(target):
    with pytest.raises(ProfileError, match="dev identity 'allen'"):
        render_target(target, dev_user="allen")


def test_guard_reads_identity_from_env(monkeypatch):
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    with pytest.raises(ProfileError, match="cannot render target 'prod'"):
        render_target("prod")


def test_unusable_identity_never_renders(monkeypatch):
    with pytest.raises(ProfileError, match="unusable developer identity"):
        render_target("dev", dev_user="***")


# --- CLI env derivation ----------------------------------------------------


def test_apply_dev_identity_exports_workspace_env(monkeypatch):
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    derived = apply_dev_identity(None)
    assert derived == {
        DEV_PATH_ENV: "volumes/warehouse/dev/allen.duckdb",
        DEV_SCHEMA_ENV: "dbt_allen",
    }


def test_apply_dev_identity_empty_without_user(monkeypatch):
    monkeypatch.delenv(DEV_USER_ENV, raising=False)
    assert apply_dev_identity(None) == {}
    monkeypatch.setenv(DEV_USER_ENV, "")
    assert apply_dev_identity("prod") == {}


def test_apply_dev_identity_rejects_prod_target(monkeypatch):
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    with pytest.raises(ProfileError, match="confined to its own workspace"):
        apply_dev_identity("prod")


def test_ensure_workspace_dir_creates_derived_parent(tmp_path, monkeypatch):
    monkeypatch.setenv(DUCKDB_PATH_ENV, str(tmp_path / "warehouse" / "offtake.duckdb"))
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    derived = apply_dev_identity("dev")

    profiles.ensure_workspace_dir(derived)

    assert (tmp_path / "warehouse" / "dev").is_dir()


def test_ensure_workspace_dir_noop_without_identity():
    profiles.ensure_workspace_dir({})  # must not raise, must not create


# --- server warehouse: schema-only isolation (warehouse-config D1/D2) ------


def _select_postgres(monkeypatch, **overrides: str) -> None:
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "postgres")
    for name, value in (
        (DB_HOST_ENV, "db.internal"),
        (DB_NAME_ENV, "analytics"),
        (DB_USER_ENV, "bt"),
        (DB_PASSWORD_ENV, "s3cret"),
        *overrides.items(),
    ):
        monkeypatch.setenv(name, value)


def test_explicit_duckdb_type_renders_exactly_as_unset(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "duckdb")
    explicit = render_target("dev", dev_user="allen")
    assert render_target("dev") == duckdb_output()
    monkeypatch.delenv(WAREHOUSE_TYPE_ENV, raising=False)
    assert explicit == render_target("dev", dev_user="allen")
    assert render_target("dev") == duckdb_output()


def test_warehouse_type_rejects_unknown_and_empty(monkeypatch):
    for bad in ("oracle", ""):
        monkeypatch.setenv(WAREHOUSE_TYPE_ENV, bad)
        with pytest.raises(ProfileError, match="OFFTAKE_WAREHOUSE_TYPE"):
            profiles.warehouse_type()


def test_postgres_render_target_is_connection_only(monkeypatch):
    _select_postgres(monkeypatch)
    rendered = render_target("dev")
    assert rendered == {
        "type": "postgres",
        "host": "db.internal",
        "port": "5432",
        "dbname": "analytics",
        "user": "bt",
        "password": "s3cret",
        "sslmode": "prefer",
    }
    assert "path" not in rendered
    assert "schema" not in rendered


def test_postgres_port_and_sslmode_override(monkeypatch):
    _select_postgres(monkeypatch, **{DB_PORT_ENV: "6543", DB_SSLMODE_ENV: "verify-full"})
    rendered = render_target("dev")
    assert rendered["port"] == "6543"
    assert rendered["sslmode"] == "verify-full"


@pytest.mark.parametrize("missing", ["OFFTAKE_DB_HOST", "OFFTAKE_DB_NAME", "OFFTAKE_DB_USER", "OFFTAKE_DB_PASSWORD"])
def test_postgres_missing_connection_var_names_it(monkeypatch, missing):
    _select_postgres(monkeypatch)
    monkeypatch.delenv(missing)
    with pytest.raises(ProfileError, match=missing):
        render_target("dev")


def test_postgres_dev_workspace_is_schema_only(monkeypatch):
    _select_postgres(monkeypatch)
    workspace = render_target("dev", dev_user="allen")
    assert workspace["type"] == "postgres"
    assert workspace["schema"] == "dbt_allen"
    assert "path" not in workspace  # server warehouse: no backing file


def test_warehouse_root_is_empty_for_server_warehouse(monkeypatch):
    _select_postgres(monkeypatch)
    assert profiles.warehouse_root() == ""
    assert profiles.warehouse_root("/srv/wh/offtake.duckdb") == ""


def test_apply_dev_identity_postgres_derives_schema_only(monkeypatch):
    _select_postgres(monkeypatch)
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    derived = apply_dev_identity("dev")
    assert derived == {DEV_SCHEMA_ENV: "dbt_allen"}  # no DEV_PATH to create


def test_unknown_type_fails_every_render_path(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "mongodb")
    with pytest.raises(ProfileError, match="OFFTAKE_WAREHOUSE_TYPE='mongodb'"):
        render_target("dev")
    with pytest.raises(ProfileError, match="OFFTAKE_WAREHOUSE_TYPE"):
        profiles.warehouse_root()


# --- databricks: server warehouse over the PAT contract (add-databricks D1) -


def _select_databricks(monkeypatch, **overrides: str) -> None:
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "databricks")
    for name, value in (
        (DB_HOST_ENV, "dbc-abc.databricks.com"),
        (DB_NAME_ENV, "analytics"),
        (DB_TOKEN_ENV, "dapi0000-1111"),
        (DB_HTTP_PATH_ENV, "/sql/1.0/warehouses/abc123"),
        *overrides.items(),
    ):
        monkeypatch.setenv(name, value)


def test_warehouse_type_accepts_databricks(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "databricks")
    assert profiles.warehouse_type() == "databricks"
    assert profiles.is_server_warehouse() is True
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "duckdb")
    assert profiles.is_server_warehouse() is False


def test_databricks_render_target_is_connection_only(monkeypatch):
    _select_databricks(monkeypatch)
    rendered = render_target("dev")
    assert rendered == {
        "type": "databricks",
        "host": "dbc-abc.databricks.com",
        "catalog": "analytics",
        "token": "dapi0000-1111",
        "http_path": "/sql/1.0/warehouses/abc123",
    }
    assert "path" not in rendered
    assert "schema" not in rendered


def test_databricks_dev_workspace_is_schema_only(monkeypatch):
    _select_databricks(monkeypatch)
    workspace = render_target("dev", dev_user="allen")
    assert workspace["type"] == "databricks"
    assert workspace["schema"] == "dbt_allen"
    assert "path" not in workspace  # server warehouse: no backing file


def test_warehouse_root_is_empty_for_databricks(monkeypatch):
    _select_databricks(monkeypatch)
    assert profiles.warehouse_root() == ""
    assert profiles.warehouse_root("/srv/wh/offtake.duckdb") == ""


def test_apply_dev_identity_databricks_derives_schema_only(monkeypatch):
    _select_databricks(monkeypatch)
    monkeypatch.setenv(DEV_USER_ENV, "allen")
    derived = apply_dev_identity("dev")
    assert derived == {DEV_SCHEMA_ENV: "dbt_allen"}  # no DEV_PATH to create


@pytest.mark.parametrize(
    "missing", ["OFFTAKE_DB_HOST", "OFFTAKE_DB_NAME", "OFFTAKE_DB_TOKEN", "OFFTAKE_DB_HTTP_PATH"]
)
def test_databricks_missing_connection_var_names_it(monkeypatch, missing):
    _select_databricks(monkeypatch)
    monkeypatch.delenv(missing)
    with pytest.raises(ProfileError, match=missing):
        render_target("dev")


# --- bigquery / redshift / snowflake (add-multi-warehouse-selection D1) ----


_FULL_BIGQUERY = {
    DB_PROJECT_ENV: "gcp-proj",
    DB_DATASET_ENV: "analytics",
    DB_KEYFILE_ENV: "/workspace/secrets/bigquery-key.json",
}
_FULL_SNOWFLAKE = {
    DB_ACCOUNT_ENV: "xy12345.us-east-1",
    DB_WAREHOUSE_ENV: "COMPUTE_WH",
    DB_NAME_ENV: "analytics",
    DB_USER_ENV: "bt",
    DB_PASSWORD_ENV: "s3cret",
}
_FULL_SERVER = {
    DB_HOST_ENV: "redshift.example.com",
    DB_NAME_ENV: "analytics",
    DB_USER_ENV: "bt",
    DB_PASSWORD_ENV: "s3cret",
}


def _select(monkeypatch, kind: str, **overrides: str) -> None:
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, kind)
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)


def test_bigquery_render_target_is_connection_only(monkeypatch):
    _select(monkeypatch, "bigquery", **_FULL_BIGQUERY)
    rendered = render_target("dev")
    assert rendered == {
        "type": "bigquery",
        "method": "service-account",
        "project": "gcp-proj",
        "dataset": "analytics",
        "keyfile": "/workspace/secrets/bigquery-key.json",
    }
    assert "path" not in rendered
    assert "schema" not in rendered


def test_redshift_render_target_is_connection_only_with_defaults(monkeypatch):
    _select(monkeypatch, "redshift", **_FULL_SERVER)
    rendered = render_target("dev")
    assert rendered == {
        "type": "redshift",
        "host": "redshift.example.com",
        "port": "5432",
        "dbname": "analytics",
        "user": "bt",
        "password": "s3cret",
        "sslmode": "prefer",
    }
    assert "path" not in rendered
    assert "schema" not in rendered


def test_redshift_reuses_the_shared_connection_overrides(monkeypatch):
    _select(monkeypatch, "redshift", **_FULL_SERVER, **{DB_PORT_ENV: "6543", DB_SSLMODE_ENV: "verify-full"})
    rendered = render_target("dev")
    assert rendered["port"] == "6543"
    assert rendered["sslmode"] == "verify-full"


def test_snowflake_render_target_is_connection_only(monkeypatch):
    _select(monkeypatch, "snowflake", **_FULL_SNOWFLAKE)
    rendered = render_target("dev")
    assert rendered == {
        "type": "snowflake",
        "account": "xy12345.us-east-1",
        "warehouse": "COMPUTE_WH",
        "database": "analytics",
        "user": "bt",
        "password": "s3cret",
    }
    assert "path" not in rendered
    assert "schema" not in rendered


def test_snowflake_role_renders_only_when_set(monkeypatch):
    _select(monkeypatch, "snowflake", **_FULL_SNOWFLAKE, **{DB_ROLE_ENV: "ANALYST"})
    assert render_target("dev")["role"] == "ANALYST"


@pytest.mark.parametrize("kind", ["bigquery", "redshift", "snowflake"])
def test_new_types_are_selectable_server_warehouses(monkeypatch, kind):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, kind)
    assert profiles.warehouse_type() == kind
    assert profiles.is_server_warehouse() is True
    assert profiles.warehouse_root() == ""
    assert profiles.warehouse_root("/srv/wh/offtake.duckdb") == ""


def test_unknown_type_error_names_every_accepted_value(monkeypatch):
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, "mongodb")
    with pytest.raises(ProfileError) as exc:
        profiles.warehouse_type()
    for kind in profiles.WAREHOUSE_TYPES:
        assert repr(kind) in str(exc.value)


@pytest.mark.parametrize(
    ("kind", "required"),
    [
        ("bigquery", ["OFFTAKE_DB_PROJECT", "OFFTAKE_DB_DATASET", "OFFTAKE_DB_KEYFILE"]),
        ("redshift", ["OFFTAKE_DB_HOST", "OFFTAKE_DB_NAME", "OFFTAKE_DB_USER", "OFFTAKE_DB_PASSWORD"]),
        (
            "snowflake",
            [
                "OFFTAKE_DB_ACCOUNT",
                "OFFTAKE_DB_WAREHOUSE",
                "OFFTAKE_DB_NAME",
                "OFFTAKE_DB_USER",
                "OFFTAKE_DB_PASSWORD",
            ],
        ),
    ],
)
def test_incomplete_config_names_every_missing_variable_at_once(monkeypatch, kind, required):
    """The single ProfileError carries the full ', '.join(missing) list (1.5)."""
    monkeypatch.setenv(WAREHOUSE_TYPE_ENV, kind)
    with pytest.raises(ProfileError) as exc:
        render_target("dev")
    assert ", ".join(required) in str(exc.value)
