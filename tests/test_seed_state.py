"""State bootstrap: `offtake artifacts seed-state` (state-management spec).

Unit coverage of ``artifacts.seed_manifest`` plus the CLI's exit-code
contract, in their own module because the shared test files carry a
500-line budget (tests/test_file_lengths.py).
"""

import json

import pytest

from offtake import artifacts, cli


class _SeedClient:
    """s3 client double for seeding: head existence check + put capture."""

    def __init__(self, exists=False):
        self.exists = exists
        self.puts = []

    def head_object(self, Bucket, Key):
        if not self.exists:
            from botocore.exceptions import ClientError

            raise ClientError(
                {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject"
            )

    def put_object(self, Bucket, Key, Body):
        self.puts.append((Bucket, Key, Body))


def _external_manifest(project_name: str = "proj") -> str:
    return json.dumps({"metadata": {"project_name": project_name}, "nodes": {}})


def _seed_project(tmp_path, project_name="my_proj"):
    proj = tmp_path / project_name
    proj.mkdir()
    (proj / "dbt_project.yml").write_text(f"name: {project_name}\n")
    return proj


def _write_manifest(path, project_name):
    path.write_text(json.dumps({"metadata": {"project_name": project_name}, "nodes": {}}))


# --- artifacts.seed_manifest (unit) ----------------------------------------


def test_seed_manifest_local_lands_in_layout(tmp_path):
    src = tmp_path / "external.json"
    src.write_text(_external_manifest())
    root = tmp_path / "store"

    written = artifacts.seed_manifest(src, str(root), "proj", "prod")

    dest = root / "proj" / "prod" / "manifest.json"
    assert written == str(dest)
    assert dest.read_text() == _external_manifest()
    assert not (dest.parent / ".manifest.json.tmp").exists()


def test_seed_manifest_rejects_invalid_manifest_writes_nothing(tmp_path):
    root = tmp_path / "store"
    dest = root / "proj" / "prod" / "manifest.json"

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json")
    with pytest.raises(artifacts.ArtifactStoreError, match="invalid JSON"):
        artifacts.seed_manifest(bad_json, str(root), "proj", "prod")

    not_object = tmp_path / "list.json"
    not_object.write_text("[]")
    with pytest.raises(artifacts.ArtifactStoreError, match="JSON object"):
        artifacts.seed_manifest(not_object, str(root), "proj", "prod")

    no_name = tmp_path / "anon.json"
    no_name.write_text("{}")
    with pytest.raises(artifacts.ArtifactStoreError, match="project_name"):
        artifacts.seed_manifest(no_name, str(root), "proj", "prod")

    assert not dest.exists()


def test_seed_manifest_rejects_foreign_project_and_keeps_existing(tmp_path):
    root = tmp_path / "store"
    dest = root / "proj" / "prod" / "manifest.json"
    dest.parent.mkdir(parents=True)
    dest.write_text('{"old": true}')
    src = tmp_path / "external.json"
    src.write_text(_external_manifest("someone_elses_project"))

    with pytest.raises(artifacts.ArtifactStoreError, match="someone_elses_project"):
        artifacts.seed_manifest(src, str(root), "proj", "prod")

    assert dest.read_text() == '{"old": true}'


def test_seed_manifest_refuses_overwrite_unless_forced(tmp_path):
    root = tmp_path / "store"
    src = tmp_path / "external.json"
    src.write_text(_external_manifest())
    dest = root / "proj" / "prod" / "manifest.json"
    dest.parent.mkdir(parents=True)
    dest.write_text('{"old": true}')

    with pytest.raises(artifacts.ArtifactStoreError, match="--force"):
        artifacts.seed_manifest(src, str(root), "proj", "prod")
    assert dest.read_text() == '{"old": true}'

    artifacts.seed_manifest(src, str(root), "proj", "prod", force=True)
    assert dest.read_text() == _external_manifest()


def test_seed_manifest_s3_puts_under_env_prefix(monkeypatch, tmp_path):
    src = tmp_path / "external.json"
    src.write_text(_external_manifest())
    fake = _SeedClient(exists=False)
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)

    written = artifacts.seed_manifest(src, "s3://store/root", "proj", "staging")

    assert written == "s3://store/root/proj/staging/manifest.json"
    assert [(b, k) for b, k, _ in fake.puts] == [("store", "root/proj/staging/manifest.json")]
    assert fake.puts[0][2] == _external_manifest().encode()


def test_seed_manifest_s3_refuses_existing_unless_forced(monkeypatch, tmp_path):
    src = tmp_path / "external.json"
    src.write_text(_external_manifest())
    fake = _SeedClient(exists=True)
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)

    with pytest.raises(artifacts.ArtifactStoreError, match="--force"):
        artifacts.seed_manifest(src, "s3://store/root", "proj", "prod")
    assert fake.puts == []

    artifacts.seed_manifest(src, "s3://store/root", "proj", "prod", force=True)
    assert len(fake.puts) == 1


# --- CLI: exit-code contract -----------------------------------------------


def test_seed_state_writes_env_key_and_reports_location(monkeypatch, tmp_path, capsys):
    store = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    proj = _seed_project(tmp_path)
    ext = tmp_path / "external.json"
    _write_manifest(ext, "my_proj")

    rc = cli.main(
        ["artifacts", "seed-state", "--project", str(proj), "--file", str(ext), "--env", "staging"]
    )

    assert rc == cli.EXIT_OK
    dest = store / "my_proj" / "staging" / "manifest.json"
    assert dest.is_file()
    assert str(dest) in capsys.readouterr().err


def test_seed_state_invalid_manifest_exits_2_writes_nothing(monkeypatch, tmp_path, capsys):
    store = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    proj = _seed_project(tmp_path)
    ext = tmp_path / "external.json"
    ext.write_text("{not json")

    rc = cli.main(["artifacts", "seed-state", "--project", str(proj), "--file", str(ext)])

    assert rc == cli.EXIT_CONFIG
    assert not (store / "my_proj" / "prod" / "manifest.json").exists()
    assert "not a dbt manifest" in capsys.readouterr().err


def test_seed_state_foreign_project_exits_2_naming_both(monkeypatch, tmp_path, capsys):
    store = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    proj = _seed_project(tmp_path)
    ext = tmp_path / "external.json"
    _write_manifest(ext, "other_project")

    rc = cli.main(["artifacts", "seed-state", "--project", str(proj), "--file", str(ext)])

    assert rc == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "other_project" in err
    assert "my_proj" in err
    assert not (store / "my_proj").exists()


def test_seed_state_refuses_overwrite_then_forces(monkeypatch, tmp_path):
    store = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(store))
    proj = _seed_project(tmp_path)
    ext = tmp_path / "external.json"
    _write_manifest(ext, "my_proj")
    dest = store / "my_proj" / "prod" / "manifest.json"
    dest.parent.mkdir(parents=True)
    dest.write_text('{"old": true}')

    rc = cli.main(["artifacts", "seed-state", "--project", str(proj), "--file", str(ext)])
    assert rc == cli.EXIT_CONFIG
    assert dest.read_text() == '{"old": true}'

    rc = cli.main(
        ["artifacts", "seed-state", "--project", str(proj), "--file", str(ext), "--force"]
    )
    assert rc == cli.EXIT_OK
    assert dest.read_text() != '{"old": true}'
