"""add-develop-preview task 2.2: the bounds — timeout, serialization, slots.

A stub dbt records enter/exit around its slow command, so same-identity
requests must interleave as enter/exit/enter/exit (never enter/enter),
different identities must overlap, and ``OFFTAKE_DEVELOP_SLOTS`` must bound
global concurrency when set. The timeout test shrinks the module timeout
constant, then proves the child is dead — not merely signaled — and that
the primitives were released for the next request.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from test_develop_executor import BASE, _stub

from offtake import artifacts, develop, develop_lease, documents
from offtake.webapi.payloads import ApiError

# parse writes the manifest; show records enter/exit in a dedicated log
# (the prelude's own spawn log stays separate) and sleeps to make overlap
# observable.
SLOW_SHOW = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "show":
    seq = os.environ["STUB_SEQ"]
    with open(seq, "a") as fh:
        fh.write("enter\\n")
    time.sleep(0.3)
    with open(seq, "a") as fh:
        fh.write("exit\\n")
    print("[]")
"""

# show waits (up to 10s) for a second entrant before exiting: two identities
# running in parallel produce enter,enter before any exit; a serialization
# bug makes the first waiter burn the whole window and still lose.
PARALLEL_SHOW = """
if cmd == "parse":
    write_json("manifest.json", MANIFEST)
elif cmd == "show":
    seq = os.environ["STUB_SEQ"]
    with open(seq, "a") as fh:
        fh.write("enter\\n")
    for _ in range(100):
        time.sleep(0.1)
        if len(open(seq).read().splitlines()) >= 2:
            break
    with open(seq, "a") as fh:
        fh.write("exit\\n")
    print("[]")
"""


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    develop.reset_bounds()
    project = tmp_path / "project"
    project.mkdir()
    scratch_root = tmp_path / "scratchroot"
    scratch_root.mkdir()
    monkeypatch.setenv("OFFTAKE_PROJECT_DIR", str(project))
    monkeypatch.setenv("OFFTAKE_DUCKDB_PATH", str(tmp_path / "warehouse" / "offtake.duckdb"))
    monkeypatch.setenv(develop.DEVELOP_ROOT_ENV, str(scratch_root))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "spawn_log.jsonl"))
    monkeypatch.setenv("STUB_ENV", str(tmp_path / "child_env.json"))
    monkeypatch.setenv("STUB_SEQ", str(tmp_path / "seq.log"))
    monkeypatch.delenv("OFFTAKE_DEVELOP_SLOTS", raising=False)
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))


def _seq(tmp_path: Path) -> list[str]:
    path = tmp_path / "seq.log"
    return path.read_text().splitlines() if path.exists() else []


def _parallel(handle, subjects: tuple[str, ...]) -> list[ApiError]:
    """Run one preview per subject against a start barrier; return raised errors."""
    errors: list[ApiError] = []
    barrier = threading.Barrier(len(subjects))

    def call(subject: str) -> None:
        try:
            barrier.wait(timeout=10)
            handle("preview", b'{"select": "m1"}', subject)
        except ApiError as exc:  # surfaced through the return value
            errors.append(exc)

    threads = [threading.Thread(target=call, args=(subject,)) for subject in subjects]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return errors


# --- timeout -----------------------------------------------------------------


def test_slow_dbt_is_killed_and_returns_the_504_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = """
if cmd == "parse":
    with open(os.environ["STUB_PID"], "w") as fh:
        fh.write(str(os.getpid()))
    time.sleep(30)
"""
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, body))
    monkeypatch.setenv("STUB_PID", str(tmp_path / "child.pid"))
    monkeypatch.setitem(develop.TIMEOUTS, "preview", 0.4)

    start = time.monotonic()
    with pytest.raises(ApiError) as excinfo:
        develop.handle("preview", b'{"select": "m1"}', "alice")
    elapsed = time.monotonic() - start

    assert (excinfo.value.status, excinfo.value.code) == (504, "execution_timeout")
    assert "preview" in str(excinfo.value)
    assert elapsed < 5  # bounded by the deadline, not by the stub's 30s sleep
    pid = int((tmp_path / "child.pid").read_text())
    with pytest.raises(ProcessLookupError):  # reaped, not orphaned
        os.kill(pid, 0)
    assert list((tmp_path / "scratchroot").iterdir()) == []  # scratch removed in finally

    # the timeout released the identity lock and the slot: next request runs
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, BASE))
    status, _ = develop.handle("preview", b'{"select": "m1"}', "alice")
    assert status == 200


def test_lease_wait_is_bounded_by_the_same_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(develop.TIMEOUTS, "preview", 0.3)
    root = artifacts.artifacts_root()  # an unexpired foreign lease, held the whole window
    documents.create_if_absent(
        root,
        f"{develop_lease.LEASE_DIR}/dave.json",
        {"owner": "foreign-holder", "expires_at": time.time() + develop_lease.LEASE_TTL},
    )
    start = time.monotonic()
    with pytest.raises(ApiError) as excinfo:
        develop.handle("preview", b'{"select": "m1"}', "dave")
    elapsed = time.monotonic() - start
    assert (excinfo.value.status, excinfo.value.code) == (504, "execution_timeout")
    assert elapsed < 2.0  # gave up at its own deadline instead of waiting forever


# --- per-identity serialization vs cross-identity parallelism ----------------


def test_same_identity_requests_never_overlap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, SLOW_SHOW))
    errors = _parallel(develop.handle, ("alice", "alice"))
    assert errors == []
    assert _seq(tmp_path) == ["enter", "exit", "enter", "exit"]


def test_different_identities_run_in_parallel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, PARALLEL_SHOW))
    errors = _parallel(develop.handle, ("alice", "bob"))
    assert errors == []
    assert _seq(tmp_path)[:2] == ["enter", "enter"]  # both inside before either left


def test_slots_env_bounds_global_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OFFTAKE_DEVELOP_SLOTS", "1")
    develop.reset_bounds()  # the semaphore is built lazily from the env
    monkeypatch.setattr(develop, "DBT", _stub(tmp_path, SLOW_SHOW))
    errors = _parallel(develop.handle, ("alice", "bob"))
    assert errors == []
    assert _seq(tmp_path) == ["enter", "exit", "enter", "exit"]  # one slot: even identities serialize
