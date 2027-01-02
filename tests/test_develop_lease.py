"""add-ha-control-plane task 6.1: the per-identity store lease (design D5).

The lease, not a process lock, is what serializes one developer's
executions — so this file proves the cross-process halves of the develop
delta: two previews for one identity handled by DIFFERENT interpreters
serialize (each ``show`` takes a per-identity warehouse ``flock``, so an
overlap would fail the payload with a single-writer error), two identities
proceed in parallel, an unexpired foreign lease still yields the 504
``execution_timeout`` envelope inside the window, an expired one is stolen,
and every path leaves the key released.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_develop_executor import BASE, _stub
from two_process import run_in_process

from offtake import artifacts, develop, develop_lease, documents
from offtake.webapi.payloads import ApiError

# A child runs one preview through the REAL handle flow in its own
# interpreter; everything the stub dbt needs travels via the environment.
CHILD = """
import json, os
from offtake import develop
from offtake.webapi.payloads import ApiError

develop.DBT = os.environ["STUB_DBT"]
try:
    status, payload = develop.handle("preview", b'{"select": "m1"}', os.environ["SUBJECT"])
except ApiError as exc:
    print(json.dumps({"status": exc.status, "code": exc.code}))
else:
    print(json.dumps({"status": status, "ok": payload.get("ok"), "errors": payload.get("errors")}))
"""

# parse writes the manifest; show takes an exclusive flock on a per-identity
# warehouse file (overlapping executions = the single-writer error), records
# enter/exit in a shared seq log, and waits up to 5s for a second entrant so
# cross-identity parallelism is observable in the log ordering.
WAREHOUSE_SHOW = """
import fcntl
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "show":
    lock_dir = os.environ["STUB_WAREHOUSE"]
    lock_file = os.path.join(lock_dir, "wh-" + os.environ.get("OFFTAKE_DEV_USER", "x"))
    warehouse = open(lock_file, "a")
    try:
        fcntl.flock(warehouse, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.stderr.write("warehouse single-writer lock error\\n")
        sys.exit(3)
    seq = os.environ["STUB_SEQ"]
    with open(seq, "a") as fh:
        fh.write("enter\\n")
    for _ in range(50):
        time.sleep(0.1)
        if len(open(seq).read().splitlines()) >= 2:
            break
    with open(seq, "a") as fh:
        fh.write("exit\\n")
    warehouse.close()
    print("[]")
"""


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shared_root: Path) -> None:
    develop.reset_bounds()
    project = tmp_path / "project"
    project.mkdir()
    scratch_root = tmp_path / "scratchroot"
    scratch_root.mkdir()
    warehouse_dir = tmp_path / "warehouses"
    warehouse_dir.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))
    monkeypatch.setenv("OFFTAKE_DUCKDB_PATH", str(tmp_path / "warehouse" / "offtake.duckdb"))
    monkeypatch.setenv(develop.DEVELOP_ROOT_ENV, str(scratch_root))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "spawn_log.jsonl"))
    monkeypatch.setenv("STUB_SEQ", str(tmp_path / "seq.log"))
    monkeypatch.setenv("STUB_WAREHOUSE", str(warehouse_dir))
    monkeypatch.delenv("OFFTAKE_DEVELOP_SLOTS", raising=False)
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, WAREHOUSE_SHOW))
    monkeypatch.setenv("STUB_DBT", develop.DBT)  # children cannot see monkeypatched attrs


def _seq(tmp_path: Path) -> list[str]:
    path = tmp_path / "seq.log"
    return path.read_text().splitlines() if path.exists() else []


def _two(subjects: tuple[str, str]) -> list[dict]:
    """Run one preview per subject, each in its own interpreter, concurrently."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(run_in_process, CHILD, timeout=120, SUBJECT=subject)
            for subject in subjects
        ]
        return [future.result() for future in futures]


# --- the develop delta's cross-process scenarios -----------------------------


def test_same_identity_serializes_across_processes(tmp_path: Path) -> None:
    results = _two(("alice", "alice"))
    assert [result["status"] for result in results] == [200, 200]
    assert all(result["ok"] for result in results)  # no warehouse single-writer lock error
    assert _seq(tmp_path) == ["enter", "exit", "enter", "exit"]


def test_different_identities_proceed_in_parallel_across_processes(tmp_path: Path) -> None:
    results = _two(("alice", "bob"))
    assert [result["status"] for result in results] == [200, 200]
    assert all(result["ok"] for result in results)
    assert _seq(tmp_path)[:2] == ["enter", "enter"]  # both inside before either left


# --- timeout, steal, release -------------------------------------------------


def test_unexpired_foreign_lease_still_times_out_in_the_window(
    monkeypatch: pytest.MonkeyPatch, shared_root: Path
) -> None:
    root = artifacts.artifacts_root()
    key = f"{develop_lease.LEASE_DIR}/dave.json"
    documents.create_if_absent(
        root, key, {"owner": "other-process", "expires_at": time.time() + develop_lease.LEASE_TTL}
    )
    monkeypatch.setitem(develop.TIMEOUTS, "preview", 0.3)
    start = time.monotonic()
    with pytest.raises(ApiError) as excinfo:
        develop.handle("preview", b'{"select": "m1"}', "dave")
    elapsed = time.monotonic() - start

    assert (excinfo.value.status, excinfo.value.code) == (504, "execution_timeout")
    assert elapsed < 2.0  # gave up at its own deadline, leaving the foreign lease untouched
    assert develop.inflight() == 0
    held = documents.get(root, key)
    assert held is not None
    assert held["owner"] == "other-process"


def test_expired_foreign_lease_is_stolen_then_released(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shared_root: Path
) -> None:
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))
    root = artifacts.artifacts_root()
    key = f"{develop_lease.LEASE_DIR}/carol.json"
    documents.create_if_absent(root, key, {"owner": "crashed-holder", "expires_at": time.time() - 1})
    status, payload = develop.handle("preview", b'{"select": "m1"}', "carol")

    assert (status, payload["ok"]) == (200, True)
    assert documents.get(root, key) is None  # released on completion


def test_a_successful_preview_releases_its_lease(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shared_root: Path
) -> None:
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))
    status, _ = develop.handle("preview", b'{"select": "m1"}', "alice")
    assert status == 200
    assert documents.get(artifacts.artifacts_root(), f"{develop_lease.LEASE_DIR}/alice.json") is None


def test_path_like_subjects_round_trip_without_leaving_the_lease_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shared_root: Path
) -> None:
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))
    root = artifacts.artifacts_root()
    lease_dir = Path(root, *develop_lease.LEASE_DIR.split("/"))
    for subject in ("a/b", "../evil", "alice smith!"):
        status, payload = develop.handle("preview", b'{"select": "m1"}', subject)
        assert (status, payload["ok"]) == (200, True)
    # every lease released, and no subject ever escaped the lease directory
    assert list(lease_dir.iterdir()) == []
