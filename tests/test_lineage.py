"""Selection recording + lineage graph reads (add-lineage-blast-radius, D1/D2).

No dbt binary: the subprocess seam (``lineage.subprocess.run``) or the
``_dbt_ls`` helper is mocked; manifests are plain fixture files.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from offtake import artifacts, lineage

# --- fixtures ---------------------------------------------------------------


MANIFEST = {
    "nodes": {
        "model.proj.orders": {
            "resource_type": "model",
            "name": "orders",
            "original_file_path": "models/orders.sql",
            "config": {"materialized": "table"},
            "description": "Order facts.",
        },
        "model.proj.customers": {
            "resource_type": "model",
            "name": "customers",
            "original_file_path": "models/customers.sql",
            "config": {"materialized": "view"},
            "description": "",
        },
        "test.proj.orders_not_null": {
            "resource_type": "test",
            "name": "orders_not_null",
            "original_file_path": "models/schema.yml",
        },
    },
    "sources": {
        "source.proj.raw.orders": {
            "resource_type": "source",
            "name": "orders",
            "original_file_path": "models/sources.yml",
        },
    },
    "exposures": {
        "exposure.proj.exec_dashboard": {
            "resource_type": "exposure",
            "name": "exec_dashboard",
            "original_file_path": "models/dashboards.yml",
        },
    },
    "parent_map": {},
    "child_map": {
        "source.proj.raw.orders": ["model.proj.orders"],
        "model.proj.orders": ["model.proj.customers", "test.proj.orders_not_null"],
        "model.proj.customers": ["exposure.proj.exec_dashboard"],
    },
}


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    (project / "target").mkdir(parents=True)
    return project


def _state(tmp_path: Path, manifest: str = "{}") -> Path:
    state = tmp_path / "state"
    state.mkdir()
    (state / "manifest.json").write_text(manifest)
    return state


def _snapshot(tmp_path: Path, selection: object | None, manifest: object) -> Path:
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    if selection is not None:
        (snapshot / "selection.json").write_text(json.dumps(selection))
    (snapshot / "manifest.json").write_text(json.dumps(manifest))
    return snapshot


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# --- record_selection (task 1.1) ---------------------------------------------


def test_record_selection_writes_both_sets(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state(tmp_path)
    seen: dict[str, tuple] = {}

    def fake_ls(select, *args):
        seen[select] = args
        return {
            "state:modified": ["model.p.a"],
            "state:modified+": ["model.p.a", "model.p.b"],
        }[select]

    monkeypatch.setattr(lineage, "_dbt_ls", fake_ls)

    assert lineage.record_selection(project, state) is True

    payload = json.loads((project / "target" / "selection.json").read_text())
    assert payload == {
        "modified": ["model.p.a"],
        "modified_downstream": ["model.p.a", "model.p.b"],
    }
    # both selections ran against the same state dir
    assert set(seen) == {"state:modified", "state:modified+"}
    assert [args[2] for args in seen.values()] == [state, state]


def test_dbt_ls_command_shape(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state(tmp_path)
    captured: dict = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["cwd"] = kwargs.get("cwd")
        return _Proc(stdout='{"unique_id": "model.p.a"}\n')

    monkeypatch.setattr(lineage.subprocess, "run", fake_run)

    assert (
        lineage._dbt_ls("state:modified", project, project, state, "prod")
        == ["model.p.a"]
    )

    args = captured["args"]
    assert args[:2] == ["dbt", "ls"]
    assert args[args.index("--state") + 1] == str(state)
    assert args[args.index("--select") + 1] == "state:modified"
    assert args[args.index("--output") + 1] == "json"
    assert args[args.index("--output-keys") + 1] == "unique_id"
    assert args[args.index("--target") + 1] == "prod"
    assert captured["cwd"] == project


def test_dbt_ls_nonzero_exit_writes_nothing(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state(tmp_path)
    stale = project / "target" / "selection.json"
    stale.write_text('{"modified": ["model.p.stale"]}')
    monkeypatch.setattr(
        lineage.subprocess, "run", lambda *a, **k: _Proc(returncode=1, stderr="boom")
    )

    assert lineage.record_selection(project, state) is False

    # stale selection cleared: a failed recording never leaves old data behind
    assert not stale.exists()


def test_record_selection_never_raises_when_dbt_missing(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state(tmp_path)

    def raise_missing(*args, **kwargs):
        raise FileNotFoundError("dbt")

    monkeypatch.setattr(lineage.subprocess, "run", raise_missing)

    assert lineage.record_selection(project, state) is False
    assert not (project / "target" / "selection.json").exists()


def test_record_selection_without_state_writes_nothing(tmp_path, monkeypatch):
    project = _project(tmp_path)
    monkeypatch.setattr(
        lineage, "_dbt_ls", lambda *a, **k: pytest.fail("dbt must not run without state")
    )

    assert lineage.record_selection(project, tmp_path / "absent") is False
    assert not (project / "target" / "selection.json").exists()


DBT_BANNER = """\
       dbt 2.0.8
   Loading profiles.yml
=======================Selected nodes=======================
"""

DBT_SUMMARY = """
New version available 2.0.20 (dbt system update)
==================== Execution Summary =====================
Finished 'list' successfully for target 'dev' [800ms]
"""


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ('{"unique_id": "model.p.a"}\n{"unique_id": "model.p.b"}\n', ["model.p.a", "model.p.b"]),
        ('{"unique_id": "model.p.a"}\n{"unique_id": "model.p.a"}\n', ["model.p.a"]),  # deduped
        ("", []),  # empty selection: nothing modified
        # dbt 2.x interleaves banner/summary with the JSON entries on stdout —
        # non-JSON lines are noise, never ids; a non-zero exit is the failure.
        (DBT_BANNER + DBT_SUMMARY, []),
        (DBT_BANNER + '{"unique_id":"model.p.a"}\n' + DBT_SUMMARY, ["model.p.a"]),
        ("model.p.a\nmodel.p.b\n", []),  # plain text is never an id
    ],
)
def test_parse_ls_output(stdout: str, expected):
    assert lineage._parse_ls_output(stdout) == expected


# --- manifest discovery (task 2.1) -------------------------------------------


def test_find_manifest_prefers_newest_run_snapshot(tmp_path):
    mount = tmp_path / "mount"
    older = mount / "runs" / "nightly" / "run-1" / "manifest.json"
    newer = mount / "runs" / "ship" / "run-2" / "manifest.json"
    for path, mtime in ((older, 1000), (newer, 2000)):
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        os.utime(path, (mtime, mtime))

    assert lineage.find_manifest(mount, "proj") == newer


def test_find_manifest_falls_back_to_artifact_store(tmp_path, monkeypatch):
    root = tmp_path / "store"
    stored = root / "proj" / "prod" / "manifest.json"
    stored.parent.mkdir(parents=True)
    stored.write_text("{}")
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(root))

    assert lineage.find_manifest(tmp_path / "no-runs", "proj") == stored


def test_find_manifest_s3_store_is_served(monkeypatch, fake_s3):
    """s3 store root: newest run snapshot by LastModified (design D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    stamp_old = datetime(2026, 1, 1, tzinfo=UTC)
    stamp_new = datetime(2026, 6, 1, tzinfo=UTC)
    fake_s3.objects["root/runs/nightly/run-1/manifest.json"] = ("{}", stamp_old)
    fake_s3.objects["root/runs/ship/run-2/manifest.json"] = ("{}", stamp_new)
    fake_s3.objects["root/runs/ship/run-2/selection.json"] = ("{}", stamp_new)

    assert lineage.find_manifest("s3://store/root", "proj") == (
        "s3://store/root/runs/ship/run-2/manifest.json"
    )


def test_find_manifest_s3_falls_back_to_env_manifest(monkeypatch, fake_s3):
    """No run snapshots → the store's ``<project>/<env>/manifest.json`` (D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    fake_s3.objects["root/proj/prod/manifest.json"] = ("{}", datetime.now(UTC))

    assert lineage.find_manifest("s3://store/root", "proj") == (
        "s3://store/root/proj/prod/manifest.json"
    )


def test_find_manifest_s3_absent_is_none(monkeypatch, fake_s3):
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")

    assert lineage.find_manifest("s3://store/root", "proj") is None


def test_find_manifest_s3_connectivity_raises(monkeypatch, fake_s3):
    from botocore.exceptions import EndpointConnectionError

    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    fake_s3.exc = EndpointConnectionError(endpoint_url="http://store")

    with pytest.raises(artifacts.ArtifactStoreError, match="cannot reach"):
        lineage.find_manifest("s3://store/root", "proj")


def test_find_manifest_local_root_with_s3_env_falls_back_to_store(
    tmp_path, monkeypatch, fake_s3
):
    """A filesystem run root misses → the env store answers, s3 branch (D2)."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, "s3://store/root")
    fake_s3.objects["root/proj/prod/manifest.json"] = ("{}", datetime.now(UTC))

    assert lineage.find_manifest(tmp_path / "no-runs", "proj") == (
        "s3://store/root/proj/prod/manifest.json"
    )


def test_find_manifest_returns_none_without_any_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "empty-store"))
    assert lineage.find_manifest(tmp_path / "no-runs", "proj") is None


# --- graph_payload (task 2.1) ------------------------------------------------


def test_graph_payload_strips_nodes_and_edges(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(MANIFEST))

    payload = lineage.graph_payload(manifest)

    assert payload is not None
    assert set(payload) == {"nodes", "edges"}
    by_id = {node["id"]: node for node in payload["nodes"]}
    assert set(by_id) == set(MANIFEST["nodes"]) | set(MANIFEST["sources"]) | set(MANIFEST["exposures"])
    for node in payload["nodes"]:
        assert set(node) == set(lineage.NODE_FIELDS)
    assert by_id["model.proj.orders"]["materialization"] == "table"
    assert by_id["source.proj.raw.orders"]["resource_type"] == "source"
    assert by_id["exposure.proj.exec_dashboard"]["resource_type"] == "exposure"
    assert by_id["test.proj.orders_not_null"]["resource_type"] == "test"
    # edges run parent -> child, never the reverse
    assert ["model.proj.orders", "model.proj.customers"] in payload["edges"]
    assert ["model.proj.customers", "model.proj.orders"] not in payload["edges"]
    assert ["source.proj.raw.orders", "model.proj.orders"] in payload["edges"]


def test_manifest_parse_cache_is_mtime_keyed(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(MANIFEST))
    mtime_ns = manifest.stat().st_mtime_ns

    first = lineage._load_manifest(manifest)
    assert first is not None
    assert lineage._load_manifest(manifest) is first  # same mtime -> cache hit

    # rewrite with an older mtime restored: cache must still serve the old parse
    manifest.write_text(json.dumps({**MANIFEST, "child_map": {}}))
    os.utime(manifest, ns=(mtime_ns, mtime_ns))
    assert lineage._load_manifest(manifest) is first

    # mtime moves forward -> invalidation
    os.utime(manifest, ns=(mtime_ns + 1_000_000_000, mtime_ns + 1_000_000_000))
    fresh = lineage._load_manifest(manifest)
    assert fresh is not None
    assert fresh is not first
    assert fresh["child_map"] == {}
    payload = lineage.graph_payload(manifest)
    assert payload is not None
    assert payload["edges"] == []  # reloaded: the emptied child_map is visible
    assert len(payload["nodes"]) == 5


def test_graph_payload_unreadable_manifest_is_none(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{not json")
    assert lineage.graph_payload(manifest) is None
    assert lineage.graph_payload(tmp_path / "absent.json") is None


# --- blast_radius (task 2.2) --------------------------------------------------


def test_blast_radius_linear_chain(tmp_path):
    snapshot = _snapshot(
        tmp_path,
        {"modified": ["model.p.a"], "modified_downstream": ["model.p.a", "model.p.b", "model.p.c"]},
        {"child_map": {"model.p.a": ["model.p.b"], "model.p.b": ["model.p.c"]}},
    )

    assert lineage.blast_radius(snapshot) == {
        "modified": ["model.p.a"],
        "downstream": ["model.p.b", "model.p.c"],
    }


def test_blast_radius_diamond_visits_each_node_once(tmp_path):
    snapshot = _snapshot(
        tmp_path,
        {"modified": ["model.p.a"], "modified_downstream": ["model.p.a"]},
        {
            "child_map": {
                "model.p.a": ["model.p.b", "model.p.c"],
                "model.p.b": ["model.p.d"],
                "model.p.c": ["model.p.d"],
            }
        },
    )

    payload = lineage.blast_radius(snapshot)

    assert payload is not None
    assert payload["downstream"] == ["model.p.b", "model.p.c", "model.p.d"]  # d not duplicated
    assert len(payload["downstream"]) == len(set(payload["downstream"]))


def test_blast_radius_missing_selection_is_not_found(tmp_path):
    snapshot = _snapshot(tmp_path, None, {"child_map": {}})
    assert lineage.blast_radius(snapshot) is None


def test_blast_radius_malformed_selection_is_not_found(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "selection.json").write_text('{"modified": "model.p.a"}')
    (snapshot / "manifest.json").write_text("{}")
    assert lineage.blast_radius(snapshot) is None


def test_blast_radius_missing_manifest_is_not_found(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "selection.json").write_text('{"modified": []}')
    assert lineage.blast_radius(snapshot) is None


def test_blast_radius_tolerates_selection_ids_absent_from_manifest(tmp_path):
    snapshot = _snapshot(
        tmp_path,
        {"modified": ["model.p.ghost"], "modified_downstream": ["model.p.ghost"]},
        {"child_map": {"model.p.a": ["model.p.b"]}},
    )

    assert lineage.blast_radius(snapshot) == {
        "modified": ["model.p.ghost"],
        "downstream": [],
    }


def test_blast_radius_modified_nodes_are_not_their_own_downstream(tmp_path):
    # both a and b are modified: b must not appear as downstream of the set
    snapshot = _snapshot(
        tmp_path,
        {"modified": ["model.p.a", "model.p.b"], "modified_downstream": []},
        {"child_map": {"model.p.a": ["model.p.b"], "model.p.b": ["model.p.c"]}},
    )

    assert lineage.blast_radius(snapshot) == {
        "modified": ["model.p.a", "model.p.b"],
        "downstream": ["model.p.c"],
    }


def test_blast_radius_empty_selection_is_an_empty_hit(tmp_path):
    snapshot = _snapshot(tmp_path, {"modified": [], "modified_downstream": []}, {"child_map": {}})
    assert lineage.blast_radius(snapshot) == {"modified": [], "downstream": []}