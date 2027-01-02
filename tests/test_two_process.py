"""The cross-process harness itself (add-ha-control-plane).

A child that shares this process's store root sees the root; a failing
child fails loudly with both streams. These two properties are what every
two-process acceptance test in this change is built on.
"""

from __future__ import annotations

import pytest
from two_process import run_in_process


def test_child_process_sees_the_shared_store_root(shared_root) -> None:
    result = run_in_process(
        "import json, os; from offtake import artifacts; "
        "print(json.dumps({'root': os.environ.get(artifacts.ARTIFACTS_ROOT_ENV)}))"
    )
    assert result["root"] == str(shared_root)


def test_a_failing_child_fails_the_test_with_both_streams(shared_root) -> None:
    with pytest.raises(AssertionError, match="second process exited 1") as failure:
        run_in_process("import sys; print('partial output'); sys.stderr.write('boom\\n'); sys.exit(1)")
    assert "partial output" in str(failure.value)
    assert "boom" in str(failure.value)
