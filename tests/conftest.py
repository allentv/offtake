"""Shared fixtures for the offtake test suite."""

import hashlib
import io
from pathlib import Path

import pytest

from offtake import artifacts

JOBS_YML = """\
version: 1
project: offtake_sample
jobs:
  - name: nightly
    schedule: "0 3 * * *"
    select: "tag:daily"
    target: dev
    freshness: true
    docs_refresh: true
  - name: on-demand
    target: dev
  - name: ship
    target: prod
    apply: true
"""


@pytest.fixture()
def jobs_file(tmp_path: Path) -> Path:
    path = tmp_path / "offtake.jobs.yml"
    path.write_text(JOBS_YML)
    return path


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route tests exercise routing, not auth: treat every request as
    authenticated (add-login guard lives in tests/test_webapi_auth.py,
    which overrides this fixture to run the real guard)."""
    from offtake import auth

    monkeypatch.setattr(
        auth,
        "session_from_cookie",
        lambda cookie: {"subject": "test", "method": "password"},
    )


@pytest.fixture(autouse=True)
def _rbac_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Role tests exercise routing, not role administration: the real store
    runs here against an isolated file, with bootstrap seeding the bypass
    subject above so default tests hold admin. test_rbac_store.py and
    test_webapi_rbac.py override this fixture to run their own posture."""
    from offtake import rbac

    monkeypatch.setenv(rbac.ROLES_FILE_ENV, str(tmp_path / "roles.json"))
    monkeypatch.setenv(rbac.BOOTSTRAP_ADMINS_ENV, "test")
    rbac.load()
    rbac._SINKS.clear()


@pytest.fixture(autouse=True)
def _isolated_audit_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Every test gets its own audit store (add-audit-log): route tests emit
    real events, and none of them may write the store-root-derived
    ``volumes/`` paths. ``OFFTAKE_AUDIT_DB`` names the object directory
    (a tmp directory here), so no test writes outside its own tmp dir;
    audit tests that need a specific location re-set the variable."""
    from offtake import audit

    monkeypatch.setenv(audit.DB_ENV, str(tmp_path / "audit"))


@pytest.fixture()
def shared_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _hermetic_artifacts_root: None,  # ordered: hermetic deletes, this one sets
) -> Path:
    """One filesystem store root shared by this process and child processes
    (add-ha-control-plane): overrides the hermetic posture deliberately —
    two-process tests need a single root, still inside the test's tmp dir."""
    root = tmp_path / "store"
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))
    return root


@pytest.fixture(autouse=True)
def _hermetic_artifacts_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """Store-root resolution is env-driven (add-object-store-snapshots D2):
    no test may inherit the invoking shell's ``OFFTAKE_ARTIFACTS_ROOT``."""
    monkeypatch.delenv(artifacts.ARTIFACTS_ROOT_ENV, raising=False)


class FakeS3Store:
    """In-memory S3 double for ``artifacts._s3_client`` (design D6).

    ``objects`` maps key -> ``(text, LastModified)``; set ``exc`` to fail
    every call (the connectivity path). Contents-listing only — no sockets,
    no credentials, no delimiter consumers among the read paths. Conditional
    writes (``If-None-Match``/``If-Match``) are honored with content-derived
    ETags, the way real S3 answers them (add-ha-control-plane D1).
    """

    def __init__(self) -> None:
        self.objects: dict[str, tuple[str | bytes, object]] = {}
        self.exc: Exception | None = None

    def _check(self) -> None:
        if self.exc is not None:
            raise self.exc

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None, ContinuationToken=None):
        self._check()
        return {
            "Contents": [
                {"Key": key, "LastModified": stamp}
                for key, (_text, stamp) in sorted(self.objects.items())
                if key.startswith(Prefix)
            ]
        }

    def get_object(self, Bucket, Key):
        from botocore.exceptions import ClientError

        self._check()
        if Key not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "NoSuchKey"}}, "GetObject"
            )
        text, _stamp = self.objects[Key]
        data = text.encode() if isinstance(text, str) else text
        return {"Body": io.BytesIO(data), "ETag": self._etag(data)}

    def head_object(self, Bucket, Key):
        from botocore.exceptions import ClientError

        self._check()
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {}

    @staticmethod
    def _etag(data: str | bytes) -> str:
        raw = data.encode() if isinstance(data, str) else data
        return hashlib.md5(raw, usedforsecurity=False).hexdigest()

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None):
        from botocore.exceptions import ClientError

        self._check()
        exists = Key in self.objects
        if IfNoneMatch == "*" and exists:
            raise ClientError(
                {"Error": {"Code": "PreconditionFailed", "Message": "precondition"}},
                "PutObject",
            )
        if IfMatch is not None:
            if not exists:
                raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not Found"}}, "PutObject")
            current, _stamp = self.objects[Key]
            if IfMatch != self._etag(current):
                raise ClientError(
                    {"Error": {"Code": "PreconditionFailed", "Message": "precondition"}},
                    "PutObject",
                )
        if isinstance(Body, bytes):
            try:
                stored = Body.decode("utf-8")  # text seeds stay text (existing assertions)
            except UnicodeDecodeError:
                stored = Body  # binary payloads (CI source archives) stay bytes
        else:
            stored = Body
        self.objects[Key] = (stored, "1970-01-01T00:00:00Z")
        return {}

    def delete_object(self, Bucket, Key):
        self._check()
        self.objects.pop(Key, None)  # S3 deletion is idempotent (a miss succeeds)
        return {}


@pytest.fixture
def fake_s3(monkeypatch: pytest.MonkeyPatch) -> FakeS3Store:
    """Route every S3 call to an in-memory store the test seeds itself."""
    store = FakeS3Store()
    monkeypatch.setattr(artifacts, "_s3_client", lambda: store)
    return store
