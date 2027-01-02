"""Property-based tests for the contract surfaces the OpenSpec deltas pin.

``test_properties.py`` pins the pure cores (job-spec parsing, DAG render,
profiles). This module pins the *cross-boundary contracts* that the
post-MVP spec deltas rely on being true of today's code:

- the D7 artifact layout agrees between local paths and ``s3://`` URIs;
- a developer identity can never escape its ``<env>`` path segment;
- the error envelope is exactly ``{"error": {"code", "message"}}`` for any
  input (the uniform shape every API-consuming contract assumes);
- job-spec strictness holds over whole input spaces: unknown keys and the
  apply<->prod coupling are always rejected.

A failure here means a spec delta claims behavior the code does not have
(or vice versa) — the fix belongs in the spec, not in the code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from offtake import webapi
from offtake.artifacts import (
    artifact_dir,
    environment_key,
    is_s3_uri,
    manifest_path,
    run_results_path,
    s3_artifact_prefix,
    s3_split,
)
from offtake.jobspec import JobSpecError, parse_job_spec
from offtake.profiles import ProfileError, sanitize_identifier

CONTRACT = settings(max_examples=50, deadline=None)

# Job-level keys accepted by parse_job_spec today (docs/job-spec.md field
# table). The property below feeds every OTHER key to the parser.
_JOB_KEYS = frozenset(
    {"name", "schedule", "select", "target", "full_refresh", "defer", "freshness", "docs_refresh", "apply"}
)

_SAFE_TEXT = st.text(st.characters(blacklist_categories=("Cs",)), max_size=40)
# A path segment with no separators: project/env are spec-author input and
# must land exactly as one D7 segment.
_SEGMENT = st.text(
    st.characters(blacklist_categories=("Cs", "Zs", "Cc"), blacklist_characters="/\\"),
    min_size=1,
    max_size=20,
)
_BUCKET = st.text(
    st.sampled_from(list("abcdefghijklmnopqrstuvwxyz0123456789-")), min_size=1, max_size=20
)
_PREFIX = st.text(st.sampled_from(list("abcdefghijklmnopqrstuvwxyz0123456789-_")), min_size=0, max_size=20)
_VALUES = st.integers() | st.none() | st.booleans() | st.text(max_size=5)


class TestEnvelopeContract:
    @CONTRACT
    @given(
        status=st.integers(400, 599),
        code=st.text(st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=40),
        message=_SAFE_TEXT,
    )
    def test_error_envelope_is_uniform_and_serializable(
        self, status: int, code: str, message: str
    ) -> None:
        """Every error body is exactly {"error": {"code", "message"}} with string values.

        This is the shape CI wrappers, the MCP facade, and every spec delta's
        error scenarios assume — it must hold for arbitrary input.
        """
        sent, body = webapi._error(status, code, message)
        assert sent == status
        assert set(body) == {"error"}
        assert set(body["error"]) == {"code", "message"}
        assert body["error"]["code"] == code
        assert body["error"]["message"] == message
        assert isinstance(body["error"]["code"], str)
        assert isinstance(body["error"]["message"], str)
        assert json.dumps(body)  # always JSON-serializable


class TestArtifactLayoutContract:
    @CONTRACT
    @given(project=_SEGMENT, env=_SEGMENT)
    def test_local_layout_follows_d7(self, project: str, env: str) -> None:
        """<root>/<project>/<env>/{manifest,run_results}.json, exactly."""
        root = Path("/store")
        directory = artifact_dir(root, project, env)
        assert directory == root / project / env
        assert manifest_path(root, project, env) == directory / "manifest.json"
        assert run_results_path(root, project, env) == directory / "run_results.json"

    @CONTRACT
    @given(bucket=_BUCKET, prefix=_PREFIX)
    def test_s3_uri_split_round_trips(self, bucket: str, prefix: str) -> None:
        uri = f"s3://{bucket}/{prefix}"
        assert is_s3_uri(uri)
        assert not is_s3_uri(f"https://{bucket}/{prefix}")
        assert s3_split(uri) == (bucket, prefix)

    @CONTRACT
    @given(root=_BUCKET, project=_SEGMENT, env=_SEGMENT, trailing=st.sampled_from(["", "/", "//"]))
    def test_s3_prefix_is_d7_and_slash_insensitive(
        self, root: str, project: str, env: str, trailing: str
    ) -> None:
        """One layout for s3 roots: trailing slashes normalize, segment ends the key."""
        base = s3_artifact_prefix(f"s3://bucket/{root}", project, env)
        assert s3_artifact_prefix(f"s3://bucket/{root}{trailing}", project, env) == base
        assert base.endswith(f"{project}/{env}")
        bucket, prefix = s3_split(base)
        assert bucket == "bucket"
        assert prefix == f"{root}/{project}/{env}"


class TestIdentitySegmentContract:
    @CONTRACT
    @given(user=st.text(max_size=30))
    def test_sanitize_identifier_yields_one_safe_segment_or_refuses(self, user: str) -> None:
        """A dev identity is [A-Za-z0-9_]+ or the workspace is refused — never traversal."""
        try:
            ident = sanitize_identifier(user)
        except ProfileError:
            return  # refusing an unusable identity is the safe outcome
        assert re.fullmatch(r"[A-Za-z0-9_]+", ident), ident
        assert "/" not in ident
        assert "\\" not in ident
        assert "." not in ident

    @CONTRACT
    @given(user=st.text(max_size=30), default=st.sampled_from(["prod", "dev", "qa"]))
    def test_environment_key_never_escapes_its_segment(self, user: str, default: str) -> None:
        """environment_key is either the default, dev-<safe>, or an explicit refusal."""
        try:
            key = environment_key(default, dev_user=user)
        except ProfileError:
            return
        assert re.fullmatch(r"[A-Za-z0-9_-]+", key), key
        assert "/" not in key
        assert ".." not in key
        if user.strip() and re.search(r"[A-Za-z0-9]", user):
            assert key.startswith("dev-") or key == default


class TestJobSpecStrictnessContract:
    @CONTRACT
    @given(key=st.text(min_size=1, max_size=20), value=_VALUES)
    def test_unknown_job_keys_always_rejected(self, key: str, value: object) -> None:
        assume(key not in _JOB_KEYS)
        with pytest.raises(JobSpecError, match="unknown key"):
            parse_job_spec({"version": 1, "project": "p", "jobs": [{"name": "j", key: value}]})

    @CONTRACT
    @given(target=st.sampled_from(["dev", "qa", "staging"]))
    def test_apply_without_prod_always_rejected(self, target: str) -> None:
        """apply: true writes prod — any other target is a config error (exit 2 contract)."""
        with pytest.raises(JobSpecError, match="requires target 'prod'"):
            parse_job_spec(
                {"version": 1, "project": "p", "jobs": [{"name": "j", "target": target, "apply": True}]}
            )

    @CONTRACT
    @given(target=st.just("prod"))
    def test_prod_without_apply_always_rejected(self, target: str) -> None:
        """Only apply jobs may write prod (docs/job-spec.md validation rule)."""
        with pytest.raises(JobSpecError, match="requires 'apply: true'"):
            parse_job_spec({"version": 1, "project": "p", "jobs": [{"name": "j", "target": target}]})