"""Dev workspace rendering in profiles.py (design D1, spec dev-isolation).

No network, no dbt: these are pure rendering tests plus env handling.
"""

import pytest

from offtake import profiles
from offtake.profiles import (
    DEV_PATH_ENV,
    DEV_SCHEMA_ENV,
    DEV_USER_ENV,
    DUCKDB_PATH_ENV,
    ProfileError,
    apply_dev_identity,
    duckdb_output,
    render_target,
    sanitize_identifier,
)


@pytest.fixture(autouse=True)
def _clean_dev_env(monkeypatch):
    """Tests must not see the invoking shell's identity/path env."""
    for var in (DEV_USER_ENV, DEV_PATH_ENV, DEV_SCHEMA_ENV, DUCKDB_PATH_ENV):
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
