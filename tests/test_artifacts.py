import pytest

from offtake import artifacts, cli, profiles
from offtake.artifacts import ArtifactStoreError


@pytest.fixture(autouse=True)
def _hermetic_artifacts_root(monkeypatch):
    """Tests must not see the invoking shell's root or dev identity env."""
    for var in (
        artifacts.ARTIFACTS_ROOT_ENV,
        profiles.DEV_USER_ENV,
        profiles.DEV_PATH_ENV,
        profiles.DEV_SCHEMA_ENV,
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    for var in (profiles.DEV_PATH_ENV, profiles.DEV_SCHEMA_ENV):
        monkeypatch.delenv(var, raising=False)


def test_uri_helpers():
    assert artifacts.is_s3_uri("s3://bucket/prefix")
    assert not artifacts.is_s3_uri("/local/path")
    assert artifacts.s3_split("s3://b/a/b") == ("b", "a/b")
    assert artifacts.s3_artifact_prefix("s3://b/root", "proj", "prod") == "s3://b/root/proj/prod"
    with pytest.raises(ArtifactStoreError, match="missing bucket"):
        artifacts.s3_split("s3://")


class FakeClient:
    def __init__(self, download_exc=None, upload_exc=None, bucket_exc=None, head_exc=None):
        self.download_exc = download_exc
        self.upload_exc = upload_exc
        self.bucket_exc = bucket_exc
        self.head_exc = head_exc
        self.downloads = []
        self.uploads = []
        self.buckets = []
        self.puts = []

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

    def head_object(self, Bucket, Key):
        if self.head_exc:
            raise self.head_exc

    def put_object(self, Bucket, Key, Body):
        self.puts.append((Bucket, Key, Body))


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
    (tmp_path / "catalog.json").write_text("{}")
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    keys = artifacts.upload_artifacts(tmp_path, "s3://b/proj/prod")
    assert keys == [
        "s3://b/proj/prod/manifest.json",
        "s3://b/proj/prod/run_results.json",
        "s3://b/proj/prod/catalog.json",
    ]
    assert len(fake.uploads) == 3

    # absent catalog (pre-change artifacts) is skipped, not an error
    (tmp_path / "catalog.json").unlink()
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    keys = artifacts.upload_artifacts(tmp_path, "s3://b/proj/prod")
    assert "s3://b/proj/prod/catalog.json" not in keys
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
    assert "--defer" in cmd
    assert "state:modified+" in cmd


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
    calls = []
    monkeypatch.setattr(cli, "_run_dbt", lambda args, cwd: calls.append(args))
    rc = cli.main(["ci", "build", "--project", "p", "--state-dir", "s3://store/proj/prod"])
    assert rc == cli.EXIT_CONFIG
    assert "cannot reach" in capsys.readouterr().err
    assert calls == []  # store outage exits 2 without running dbt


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


# --- environment key: dev-<user> (D7 segment) ------------------------------


def test_environment_key_unchanged_without_identity():
    assert artifacts.dev_environment() is None
    assert artifacts.environment_key() == "prod"
    assert artifacts.environment_key(default="ci") == "ci"
    monkeypatch_free = artifacts.environment_key(dev_user="")
    assert monkeypatch_free == "prod"


def test_environment_key_derives_dev_segment(monkeypatch):
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")
    assert artifacts.dev_environment() == "dev-allen"
    assert artifacts.environment_key() == "dev-allen"
    assert artifacts.environment_key(default="ci") == "dev-allen"


def test_environment_key_sanitizes_hostile_identity():
    assert artifacts.dev_environment("../allen") == "dev-allen"
    assert artifacts.environment_key(dev_user="allen smith") == "dev-allen_smith"


def test_store_run_artifacts_copies_into_local_layout(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "manifest.json").write_text("{}")
    (target / "run_results.json").write_text("{}")
    (target / "catalog.json").write_text("{}")
    root = tmp_path / "store"

    written = artifacts.store_run_artifacts(target, str(root), "proj", "dev-allen")

    stored = root / "proj" / "dev-allen"
    assert (stored / "manifest.json").is_file()
    assert (stored / "run_results.json").is_file()
    assert (stored / "catalog.json").is_file()
    assert len(written) == 3


def test_store_run_artifacts_succeeds_without_catalog(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "manifest.json").write_text("{}")
    (target / "run_results.json").write_text("{}")
    root = tmp_path / "store"

    written = artifacts.store_run_artifacts(target, str(root), "proj", "dev-allen")

    stored = root / "proj" / "dev-allen"
    assert not (stored / "catalog.json").exists()
    assert len(written) == 2


def test_store_run_artifacts_requires_manifest(tmp_path):
    (tmp_path / "target").mkdir()
    with pytest.raises(ArtifactStoreError, match="no manifest.json"):
        artifacts.store_run_artifacts(tmp_path / "target", str(tmp_path / "store"), "p", "prod")


def test_push_derives_dev_key_under_identity(monkeypatch, tmp_path):
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "manifest.json").write_text("{}")
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")

    rc = cli.main(["artifacts", "push", "--project", str(tmp_path), "--to", "s3://store/root"])

    assert rc == 0
    assert fake.uploads[0][1:] == ("store", f"root/{tmp_path.name}/dev-allen/manifest.json")


def test_push_explicit_env_wins_over_identity(monkeypatch, tmp_path):
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "manifest.json").write_text("{}")
    fake = FakeClient()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)
    monkeypatch.setenv(profiles.DEV_USER_ENV, "allen")

    rc = cli.main(
        ["artifacts", "push", "--project", str(tmp_path), "--env", "prod", "--to", "s3://store/root"]
    )

    assert rc == 0
    assert fake.uploads[0][1:] == ("store", f"root/{tmp_path.name}/prod/manifest.json")


# --- list_environments (environment settings, design D1) -------------------


def test_list_environments_local_populated(tmp_path):
    store = tmp_path / "store"
    (store / "proj" / "prod").mkdir(parents=True)
    (store / "proj" / "prod" / "manifest.json").write_text("{}")
    (store / "proj" / "prod" / "catalog.json").write_text("{}")
    (store / "proj" / "dev-allen").mkdir()
    (store / "proj" / "dev-allen" / "manifest.json").write_text("{}")
    (store / "proj" / "ci").mkdir()
    (store / "proj" / "ci" / "run_results.json").write_text("{}")
    (store / "proj" / "stray.json").write_text("{}")  # files at project level are not environments
    (store / "proj" / ".tmp").mkdir()  # dot-dirs are scratch, not environments

    environments = artifacts.list_environments(str(store), "proj")

    assert [key for key, *_ in environments] == ["ci", "dev-allen", "prod"]
    by_key = {key: (manifest, catalog, written) for key, manifest, catalog, written in environments}
    assert by_key["prod"][:2] == (True, True)
    assert by_key["dev-allen"][:2] == (True, False)
    assert by_key["ci"][:2] == (False, False)
    for manifest, catalog, written in by_key.values():
        assert written is not None
        assert written.tzinfo is not None


def test_list_environments_local_empty(tmp_path):
    assert artifacts.list_environments(str(tmp_path), "proj") == []
    (tmp_path / "proj").mkdir()
    assert artifacts.list_environments(str(tmp_path), "proj") == []


def test_list_environments_s3(monkeypatch):
    import datetime as dt

    stamp = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)
    fake = ListingClient(
        common=["root/proj/dev-allen/", "root/proj/prod/"],
        contents={
            "root/proj/prod/": [
                {"Key": "root/proj/prod/manifest.json", "LastModified": stamp},
                {"Key": "root/proj/prod/catalog.json", "LastModified": stamp},
            ],
            "root/proj/dev-allen/": [
                {"Key": "root/proj/dev-allen/manifest.json", "LastModified": stamp},
            ],
        },
    )
    monkeypatch.setattr(artifacts, "_s3_client", lambda: fake)

    environments = artifacts.list_environments("s3://store/root", "proj")

    assert environments == [
        ("dev-allen", True, False, stamp),
        ("prod", True, True, stamp),
    ]
    assert fake.delimited == [("store", "root/proj/")]
    assert fake.plain == ["root/proj/dev-allen/", "root/proj/prod/"]


def test_list_environments_s3_access_denied(monkeypatch):
    monkeypatch.setattr(artifacts, "_s3_client", lambda: ListingClient(exc=_client_error("AccessDenied")))

    with pytest.raises(ArtifactStoreError, match="cannot list s3://store/root/proj/"):
        artifacts.list_environments("s3://store/root", "proj")


class ListingClient:
    """Minimal list_objects_v2 fake: one discovery call, per-prefix contents."""

    def __init__(self, common=None, contents=None, exc=None):
        self.common = common or []
        self.contents = contents or {}
        self.exc = exc
        self.delimited = []
        self.plain = []

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None):
        if self.exc:
            raise self.exc
        if Delimiter:
            self.delimited.append((Bucket, Prefix))
            return {"CommonPrefixes": [{"Prefix": p} for p in self.common if p.startswith(Prefix)]}
        self.plain.append(Prefix)
        return {"Contents": self.contents.get(Prefix, [])}


# --- event store (ci/events, design D5) ------------------------------------


def test_event_location_layout_and_id_encoding(tmp_path):
    location = artifacts.event_location(tmp_path, "proj", "evt-1")
    assert str(location) == str(tmp_path / "_events" / "proj" / "evt-1.json")
    # A hostile id stays one segment: slashes percent-encoded, never traversal.
    hostile = artifacts.event_location(tmp_path, "proj", "../../etc/passwd")
    assert str(hostile).startswith(str(tmp_path / "_events" / "proj"))


def test_event_local_round_trip(tmp_path):
    record = {"envelope": {"id": "evt-1"}, "recorded_at": "2027-01-01T00:00:00.000000Z", "action": None}
    assert not artifacts.event_exists(tmp_path, "proj", "evt-1")
    written = artifacts.write_event(tmp_path, "proj", "evt-1", record)
    assert written == str(tmp_path / "_events" / "proj" / "evt-1.json")
    assert artifacts.event_exists(tmp_path, "proj", "evt-1")
    assert artifacts.read_event(tmp_path, "proj", "evt-1") == record
    assert artifacts.read_event(tmp_path, "proj", "missing") is None


def test_event_s3_key_layout(fake_s3):
    store = "s3://bucket/root"
    record = {"envelope": {"id": "evt-1"}, "recorded_at": "t", "action": None}
    artifacts.write_event(store, "proj", "evt-1", record)
    assert "root/_events/proj/evt-1.json" in fake_s3.objects
    assert artifacts.event_exists(store, "proj", "evt-1")
    assert artifacts.read_event(store, "proj", "evt-1") == record
    assert not artifacts.event_exists(store, "proj", "other")


def test_event_read_rejects_corrupt_record(tmp_path):
    path = tmp_path / "_events" / "proj" / "evt-1.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    with pytest.raises(ArtifactStoreError, match="not JSON"):
        artifacts.read_event(tmp_path, "proj", "evt-1")
