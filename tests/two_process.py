"""Cross-process test harness (add-ha-control-plane).

One filesystem store root, two interpreters: ``shared_root`` points this
process and any child at the same store, ``run_in_process`` executes a
snippet in a fresh Python process and returns the JSON it prints on its
last stdout line. Children inherit the ambient environment (role posture,
audit location, store root), so a flow started in one process can finish
in another — the whole acceptance surface of this change: the state lives
in the store, not in either process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

__all__ = ["run_in_process"]


def run_in_process(script: str, *, timeout: int = 60, **env: str) -> Any:
    """Run ``script`` in a fresh interpreter; it must print one JSON line.

    The child inherits this process's environment (test posture for roles
    and locations) with ``env`` overlaid. A non-zero exit, a timeout, or
    unparseable output fails the test with both streams attached — a child
    that cannot run is a failed assertion, never a skip.
    """
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"second process exited {result.returncode}\n--- stdout ---\n"
            f"{result.stdout}\n--- stderr ---\n{result.stderr}"
        )
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise AssertionError(f"second process printed no JSON line\n{result.stderr}")
    try:
        return json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"second process last line is not JSON: {lines[-1]!r}\n{result.stderr}"
        ) from exc
