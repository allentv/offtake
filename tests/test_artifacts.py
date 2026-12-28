import pytest

from offtake import artifacts, cli
from offtake.artifacts import ArtifactStoreError


@pytest.fixture(autouse=True)
def _hermetic_artifacts_root(monkeypatch):
    """Tests must not see the invoking shell's OFFTAKE_ARTIFACTS_ROOT."""
    monkeypatch.delenv(artifacts.ARTIFACTS_ROOT_ENV, raising=False)


def test_uri_helpers():
    assert artifacts.is_s3_uri("s3://bucket/prefix")
    assert not artifacts.is_s3_uri("/local/path")
    assert artifacts.s3_split("s3://b/a/b") == ("b", "a/b")
    assert artifacts.s3_artifact_prefix("s3://b/root", "proj", "prod") == "s3://b/root/proj/prod"
    with pytest.raises(ArtifactStoreError, match="missing bucket"):
        artifacts.s3_split("s3://")


class FakeClient:
    def __init__(self, download_exc=None, upload_exc=None, bucket_exc=None):
        self.download_exc = download_exc
        self.upload_exc = upload_exc
        self.bucket_exc = bucket_exc
        self.downloads = []
        self.uploads = []
        self.buckets = []

    def download_file(self, bucket, key, dest):
        self.downloads.append((bucket, key, dest))
        if self.download_exc:
            raise self.download_exc

    def upload_file(self, src, bucket, key):
        self.uploads.append((src, bucket, key))
        if self.upload_exc:
            raise self.upload_exc

    def create_bucket(self, Bucket):
        self.buckets.append(Bucket)
        if self.bucket_exc:
            raise self.bucket_exc


def _client_error(code):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": code}}, "DownloadFile")


def test_fetch_manifest_success(monkeypatch, tmp_path):
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    assert artifacts.fetch_manifest("s3://b/proj/prod", tmp_path) is True
    assert fake.downloads == [("b", "proj/prod/manifest.json", str(tmp_path / "manifest.json"))]


def test_fetch_manifest_cold_start_is_false(monkeypatch, tmp_path):
    fake = FakeClient(download_exc=_client_error("NoSuchKey"))
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    assert artifacts.fetch_manifest("s3://b/proj/prod", tmp_path) is False


def test_fetch_manifest_connectivity_is_hard_error(monkeypatch, tmp_path):
    from botocore.exceptions import EndpointConnectionError

    fake = FakeClient(download_exc=EndpointConnectionError(endpoint_url="http://x"))
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    with pytest.raises(ArtifactStoreError, match="cannot reach"):
        artifacts.fetch_manifest("s3://b/proj/prod", tmp_path)


def test_fetch_manifest_other_client_error_is_hard_error(monkeypatch, tmp_path):
    fake = FakeClient(download_exc=_client_error("AccessDenied"))
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    with pytest.raises(ArtifactStoreError, match="cannot read"):
        artifacts.fetch_manifest("s3://b/proj/prod", tmp_path)


def test_upload_artifacts(monkeypatch, tmp_path):
    (tmp_path / "manifest.json").write_text("{}")
    (tmp_path / "run_results.json").write_text("{}")
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    keys = artifacts.upload_artifacts(tmp_path, "s3://b/proj/prod")
    assert keys == ["s3://b/proj/prod/manifest.json", "s3://b/proj/prod/run_results.json"]
    assert len(fake.uploads) == 2


def test_upload_requires_manifest(monkeypatch, tmp_path):
    monkeypatch.setattr(artifacts, "_s3_client", lambda: FakeClient())
    with pytest.raises(ArtifactStoreError, match="no manifest.json"):
        artifacts.upload_artifacts(tmp_path, "s3://b/proj/prod")


def test_upload_wraps_s3_upload_failed(monkeypatch, tmp_path):
    import boto3

    (tmp_path / "manifest.json").write_text("{}")
    fake = FakeClient(upload_exc=boto3.exceptions.S3UploadFailedError("denied"))
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    with pytest.raises(ArtifactStoreError, match="cannot write"):
        artifacts.upload_artifacts(tmp_path, "s3://b/proj/prod")


def test_ensure_bucket_creates_and_tolerates_existing(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    artifacts.ensure_bucket("store")
    assert fake.buckets == ["store"]

    already = FakeClient(bucket_exc=_client_error("BucketAlreadyOwnedByYou"))
    monkeypatch.setattr(artifacts, "_s3_client", lambda: already)
    artifacts.ensure_bucket("store")  # no raise

    foreign = FakeClient(bucket_exc=_client_error("AccessDenied"))
    monkeypatch.setattr(artifacts, "_s3_client", lambda: foreign)
    with pytest.raises(ArtifactStoreError, match="cannot create bucket"):
        artifacts.ensure_bucket("store")


def test_ensure_cli_rejects_local_root(capsys):
    from offtake import cli as cli_mod

    rc = cli_mod.main(["artifacts", "ensure", "--to", "/local/path"])
    assert rc == cli_mod.EXIT_CONFIG
    assert "s3://" in capsys.readouterr().err


# --- CLI integration -------------------------------------------------------


def test_push_rejects_local_root(monkeypatch, tmp_path, capsys):
    rc = cli.main(["artifacts", "push", "--project", str(tmp_path)])
    assert rc == cli.EXIT_CONFIG
    assert "s3://" in capsys.readouterr().err


def test_push_uploads_and_composes_prefix(monkeypatch, tmp_path):
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "manifest.json").write_text("{}")
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    rc = cli.main(
        ["artifacts", "push", "--project", str(tmp_path), "--to", "s3://store/root"]
    )
    assert rc == 0
    # <root>/<project dir name>/<env> — same layout as the local store (D7)
    assert fake.uploads[0][1:] == ("store", f"root/{tmp_path.name}/prod/manifest.json")


def test_push_without_manifest_is_config_error(monkeypatch, tmp_path):
    monkeypatch.setattr(artifacts, "_s3_client", lambda: FakeClient())
    rc = cli.main(["artifacts", "push", "--project", str(tmp_path), "--to", "s3://store/root"])
    assert rc == cli.EXIT_CONFIG


def test_build_with_s3_state_fetches_manifest(monkeypatch, tmp_path, capsys):
    fetched = {}
    monkeypatch.setattr(
        artifacts,
        "fetch_manifest",
        lambda uri, dest: (fetched.update(uri=uri) or True),
    )
    rec_calls = []

    def fake_run(args, cwd):
        rec_calls.append(args)
        return 0

    monkeypatch.setattr(cli, "_run_dbt", fake_run)
    rc = cli.main(
        ["ci", "build", "--project", "p", "--state-dir", "s3://store/root/proj/prod"]
    )
    assert rc == 0
    assert fetched["uri"] == "s3://store/root/proj/prod"
    (cmd,) = rec_calls
    assert "--defer" in cmd and "state:modified+" in cmd


def test_build_s3_cold_start_falls_back(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(artifacts, "fetch_manifest", lambda uri, dest: False)
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: 0)
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", "s3://store/proj/prod"])
    assert rc == 0
    assert "state comparison" in capsys.readouterr().err


def test_build_s3_connectivity_fails_hard(monkeypatch, capsys):
    def boom(uri, dest):
        raise ArtifactStoreError("cannot reach object store for s3://store: down")

    monkeypatch.setattr(artifacts, "fetch_manifest", boom)
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", "s3://store/proj/prod"])
    assert rc == cli.EXIT_CONFIG
    assert "cannot reach" in capsys.readouterr().err


def test_state_dir_default_composes_s3_prefix(monkeypatch, tmp_path):
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    parser = cli.build_parser()
    args = parser.parse_args(["ci", "build", "--project", str(tmp_path)])
    assert cli._state_dir(args) == f"s3://store/root/{tmp_path.name}/prod"


def test_project_identity_uses_dbt_project_name(monkeypatch, tmp_path):
    # host dir name differs from container dir name — the dbt name is stable
    (tmp_path / "dbt_project.yml").write_text("name: my_analytics\nversion: '1.0'\n")
    assert cli._project_identity(tmp_path) == "my_analytics"
    # fallback when no/invalid project file
    bare = tmp_path / "workspace"
    bare.mkdir()
    assert cli._project_identity(bare) == "workspace"


def test_state_dir_keys_on_dbt_project_name(monkeypatch, tmp_path):
    (tmp_path / "dbt_project.yml").write_text("name: my_analytics\n")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    args = cli.build_parser().parse_args(["ci", "build", "--project", str(tmp_path)])
    assert cli._state_dir(args) == "s3://store/root/my_analytics/prod"
