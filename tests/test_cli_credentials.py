"""CLI tests for `offtake credentials issue|list|revoke|rotate` and api_headers (add-machine-credentials 1.3/6.1)."""

from pathlib import Path

import pytest

from offtake import cli, credentials


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """Point the credential store at a fresh tmp file; neutralize dev identity and OFFTAKE_TOKEN."""
    from offtake import profiles

    monkeypatch.setenv(credentials.STORE_ENV, str(tmp_path / "credentials.json"))
    monkeypatch.delenv(profiles.DEV_USER_ENV, raising=False)
    monkeypatch.delenv(cli.TOKEN_ENV, raising=False)
    yield


def _store() -> credentials.CredentialStore:
    return credentials.CredentialStore(credentials.store_location())


def _path() -> Path:
    """The fs location under test — the fixture pins a filesystem override."""
    location = credentials.store_location()
    assert isinstance(location, Path)
    return location


# --- issue ------------------------------------------------------------------


def test_issue_prints_token_alone_on_stdout(monkeypatch, capsys):
    rc = cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run", "--scope", "agent:write"])
    assert rc == cli.EXIT_OK
    out = capsys.readouterr().out
    token = out.strip()
    assert out.count("\n") == 1  # exactly one line, nothing around it
    assert token.startswith("otk_")
    assert token.split("_", 2)[1]  # id segment present
    # the token validates against the store it just created
    assert _store().validate(token) is not None


def test_list_never_prints_token_or_hash(monkeypatch, capsys):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    token = capsys.readouterr().out.strip()
    assert cli.main(["credentials", "list"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert token not in out
    assert "token_hash" not in out
    assert "ci-bot" in out and "ci:run" in out  # metadata is there


def test_issue_unknown_scope_exits_2_and_lists_valid_scopes(monkeypatch, capsys):
    rc = cli.main(["credentials", "issue", "--name", "x", "--scope", "nope:all"])
    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "nope:all" in err
    for scope in credentials.SCOPE_NAMES:
        assert scope in err
    assert not _path().exists()  # nothing written


def test_issue_scope_registry_is_the_whole_vocabulary(monkeypatch):
    for scope in sorted(credentials.SCOPE_NAMES):
        assert cli.main(["credentials", "issue", "--name", f"n-{scope}", "--scope", scope]) == cli.EXIT_OK


def test_issue_requires_at_least_one_scope(monkeypatch):
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["credentials", "issue", "--name", "x"])
    assert excinfo.value.code == 2  # argparse usage error


def test_issue_creates_store_with_parents(monkeypatch, tmp_path, capsys):
    nested = tmp_path / "deep" / "creds" / "credentials.json"
    monkeypatch.setenv(credentials.STORE_ENV, str(nested))
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    token = capsys.readouterr().out.strip()
    assert nested.is_file()
    assert credentials.CredentialStore(nested).validate(token) is not None


def test_issue_hash_only_storage(monkeypatch, tmp_path):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    raw = _path().read_text(encoding="utf-8")
    assert "otk_" not in raw  # plaintext token never lands on disk


# --- subject (design D3) -----------------------------------------------------


def test_subject_defaults_to_name(monkeypatch):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    (entry,) = _store().list()
    assert entry["subject"] == "ci-bot"


def test_explicit_subject_is_stored(monkeypatch):
    rc = cli.main(
        ["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run", "--subject", "release-bot"]
    )
    assert rc == cli.EXIT_OK
    (entry,) = _store().list()
    assert entry["subject"] == "release-bot"
    assert entry["name"] == "ci-bot"


# --- missing store / unknown id (exit 2) ------------------------------------


@pytest.mark.parametrize("command", [["list"], ["revoke", "abc"], ["rotate", "abc"]])
def test_missing_store_exits_2(monkeypatch, capsys, command):
    rc = cli.main(["credentials", *command])
    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "no credential store" in err
    assert "Traceback" not in err


def test_unknown_id_revoke_and_rotate_exit_2(monkeypatch, capsys):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    capsys.readouterr()
    for command in (["revoke", "deadbeef"], ["rotate", "deadbeef"]):
        rc = cli.main(["credentials", *command])
        assert rc == cli.EXIT_CONFIG
        err = capsys.readouterr().err
        assert "deadbeef" in err
        assert "Traceback" not in err
    assert cli.main(["credentials", "list"]) == cli.EXIT_OK  # store untouched


# --- revoke / rotate ---------------------------------------------------------


def test_revoke_confirms_on_stdout_and_invalidates(monkeypatch, capsys):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    token = capsys.readouterr().out.strip()
    cid = token.split("_", 2)[1]
    assert _store().validate(token) is not None

    assert cli.main(["credentials", "revoke", cid]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert cid in out and token not in out  # confirmation carries no secret
    assert _store().validate(token) is None


def test_rotate_prints_new_token_alone_and_old_one_dies(monkeypatch, capsys):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    old = capsys.readouterr().out.strip()
    cid = old.split("_", 2)[1]

    assert cli.main(["credentials", "rotate", cid]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    new = out.strip()
    assert new.startswith(f"otk_{cid}_")
    assert new != old
    store = _store()
    assert store.validate(new) is not None
    assert store.validate(old) is None  # old secret no longer validates
    (entry,) = store.list()
    assert entry["id"] == cid and entry["name"] == "ci-bot"  # identity survives rotation


def test_rotated_token_is_not_stored_in_plaintext(monkeypatch, capsys):
    assert cli.main(["credentials", "issue", "--name", "ci-bot", "--scope", "ci:run"]) == cli.EXIT_OK
    old = capsys.readouterr().out.strip()
    assert cli.main(["credentials", "rotate", old.split("_", 2)[1]]) == cli.EXIT_OK
    new = capsys.readouterr().out.strip()
    # neither secret lands on disk: only sha256 hashes are persisted
    raw_store = _path().read_text(encoding="utf-8")
    assert old not in raw_store and new not in raw_store
    assert "otk_" not in raw_store


# --- api_headers (task 6.1) ---------------------------------------------------


def test_api_headers_reads_token_from_env(monkeypatch):
    monkeypatch.setenv(cli.TOKEN_ENV, "sekrit-token")
    assert cli.api_headers() == {"Authorization": "Bearer sekrit-token"}
    monkeypatch.setenv(cli.TOKEN_ENV, "  padded  ")
    assert cli.api_headers() == {"Authorization": "Bearer padded"}  # strip() before use


def test_api_headers_without_token_is_empty(monkeypatch):
    monkeypatch.delenv(cli.TOKEN_ENV, raising=False)
    assert cli.api_headers() == {}
    monkeypatch.setenv(cli.TOKEN_ENV, "")
    assert cli.api_headers() == {}
    monkeypatch.setenv(cli.TOKEN_ENV, "   ")
    assert cli.api_headers() == {}
