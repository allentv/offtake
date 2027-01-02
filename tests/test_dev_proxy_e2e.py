"""End-to-end dev-proxy grant lifecycle (add-dev-proxy task 8.1).

The binding scenario runs against the real stack: a real uvicorn server
thread on loopback, the real login flow whose ``open_url`` hook plays the
browser (it parses the approval URL and POSTs the decision with a real
session cookie), ``dev up`` as a real subprocess serving AF_UNIX, a real
admin revoke, the CLI's exit-2 re-login seam, and a re-login that restores
access. No webbrowser.open, no mocked routes, no external network.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from offtake import artifacts, auth, cli, devlogin, proxy, rbac
from offtake.webapi import get_app

# Loopback-only bounds: generous for a cold subprocess import, tight enough
# that a hang fails this test rather than the suite.
DEADLINE = 20.0
INTERVAL = 0.02
LOGIN_TIMEOUT = 10.0


@pytest.fixture(autouse=True)
def _authenticated_by_default(monkeypatch, tmp_path, _hermetic_artifacts_root) -> None:
    """Override the shared conftest bypass (pattern from
    tests/test_webapi_auth.py): this module runs the real guard, so
    sessions are real store records under an isolated per-test root."""
    monkeypatch.setenv(artifacts.ARTIFACTS_ROOT_ENV, str(tmp_path / "store"))


@pytest.fixture(autouse=True)
def _isolated_dev_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Per-test device state, and no ambient token/endpoint identity that
    could short-circuit the device-signature path under test."""
    for var in (
        "OFFTAKE_TOKEN",
        "OFFTAKE_ENDPOINT",
        "OFFTAKE_API_URL",
        "OFFTAKE_PROXY_SOCKET",
        "OFFTAKE_UPSTREAM",
        "OFFTAKE_DEV_USER",
        "OFFTAKE_PROJECT_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OFFTAKE_DEVICES_FILE", str(tmp_path / "devices.json"))
    monkeypatch.setenv("OFFTAKE_DEV_STATE_DIR", str(tmp_path / "dev"))


@pytest.fixture
def stack(jobs_file: Path) -> Iterator[str]:
    """A real uvicorn server on an ephemeral loopback port (adopt-fastapi-stack D5)."""
    app = get_app()
    # Process-wide jobs-file seam for the real server path (the facade
    # injects its own; uvicorn has no per-request keyword arguments).
    app.state.jobs_file = jobs_file
    config = uvicorn.Config(app=app, host="127.0.0.1", port=0, log_level="warning", log_config=None)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + DEADLINE
        while not server.started:
            assert time.time() < deadline, "uvicorn did not start in time"
            time.sleep(INTERVAL)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=DEADLINE)
        assert not thread.is_alive()
        app.state.jobs_file = None


def _cookie(token: str) -> str:
    return f"offtake_session={token}"


def _request(
    method: str, url: str, *, cookie: str | None = None, payload: Any | None = None
) -> tuple[int, Any]:
    """One small real HTTP round-trip — the browser's side of the flow."""
    data = json.dumps(payload if payload is not None else {}).encode()
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    if cookie:
        request.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(request, timeout=DEADLINE) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    return status, json.loads(raw) if raw else {}


def _approve_hook(base: str, cookie: str, errors: list[str]) -> Callable[[str], None]:
    """The stand-in browser: parse request_id off the approval URL, approve.

    run_login swallows hook exceptions (best-effort opener), so failures are
    recorded here and asserted by the caller instead of raised inline.
    """

    def open_url(url: str) -> None:
        request_ids = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("request_id", [])
        if not request_ids:
            errors.append(f"approval URL carried no request_id: {url}")
            return
        status, payload = _request(
            "POST",
            f"{base}/api/auth/device-requests/{request_ids[0]}/approve",
            cookie=cookie,
        )
        if status != 200 or not isinstance(payload, dict) or payload.get("status") != "approved":
            errors.append(f"approve failed: HTTP {status} {payload!r}")

    return open_url


def _login(base: str, cookie: str, errors: list[str]) -> int:
    """The real dev login flow in-process; the hook approves over HTTP."""
    return devlogin.run_login(
        base,
        http=cli._http_json,
        open_url=_approve_hook(base, cookie, errors),
        poll_interval=0.05,
        timeout=LOGIN_TIMEOUT,
    )


def test_grant_lifecycle_login_proxy_revoke_relogin(
    stack: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = stack
    state_dir = tmp_path / "dev"
    rbac.set_role("alice", "developer")  # GET /api/jobs declares `read`
    alice = _cookie(auth.create_session("alice", "password"))
    admin = _cookie(auth.create_session("test", "password"))  # bootstrap admin

    # --- 1-2. dev login over real HTTP; the hook plays the browser --------
    errors: list[str] = []
    assert _login(base, alice, errors) == 0
    assert errors == []
    identity = json.loads((state_dir / "identity.json").read_text())
    assert set(identity) == {"device_id", "subject", "endpoint", "public_key"}
    assert identity["subject"] == "alice"
    assert identity["endpoint"] == base
    device_id = identity["device_id"]

    # --- 3. dev up as a real subprocess; the socket is owner-restricted ---
    proc = subprocess.Popen(
        [sys.executable, "-m", "offtake.cli", "dev", "up", "--upstream", base],
        env={**os.environ, "OFFTAKE_DEV_STATE_DIR": str(state_dir)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    sock = state_dir / "proxy.sock"
    try:
        deadline = time.monotonic() + DEADLINE
        while not sock.exists():
            if proc.poll() is not None:
                _out, err = proc.communicate()
                raise AssertionError(
                    f"dev up exited early ({proc.returncode}): {err.decode(errors='replace')}"
                )
            assert time.monotonic() < deadline, "proxy socket never appeared"
            time.sleep(INTERVAL)
        assert stat.S_IMODE(sock.stat().st_mode) == 0o600

        # --- 4. proxied authenticated call carries the device signature ---
        proxy.install_transport()
        endpoint = "unix://" + urllib.parse.quote(str(sock), safe="")
        status, payload = cli._http_json("GET", f"{endpoint}/api/jobs")
        assert status == 200, payload
        assert isinstance(payload, dict)
        assert "jobs" in payload

        # --- 5. the admin revokes the grant -------------------------------
        status, payload = _request("DELETE", f"{base}/api/auth/devices/{device_id}", cookie=admin)
        assert status == 200, payload
        assert payload == {"device_id": device_id, "revoked": True}

        # --- 6. the next call relays 401 + instruction and exits 2 --------
        project = tmp_path / "proj"
        (project / "target").mkdir(parents=True)
        (project / "target" / "manifest.json").write_text(
            json.dumps({"metadata": {"project_name": "x"}, "nodes": {}})
        )
        rc = cli.main(
            [
                "artifacts",
                "push",
                "--via",
                "api",
                "--project",
                str(project),
                "--env",
                "prod",
                "--api-url",
                endpoint,
            ]
        )
        assert rc == 2
        err = capsys.readouterr().err
        assert "HTTP 401" in err
        assert "device grant is unknown or revoked" in err  # the relayed envelope
        assert "offtake dev login" in err  # the re-login instruction

        # --- 7. re-login restores access (same device, grant upserted) ----
        errors.clear()
        assert _login(base, alice, errors) == 0
        assert errors == []
        assert json.loads((state_dir / "identity.json").read_text())["device_id"] == device_id
        status, payload = cli._http_json("GET", f"{endpoint}/api/jobs")
        assert status == 200, payload
        assert isinstance(payload, dict)
        assert "jobs" in payload

        # --- clean shutdown: Ctrl-C exits 0 and unlinks the socket --------
        proc.send_signal(signal.SIGINT)
        proc.communicate(timeout=20)
        assert proc.returncode == 0
        assert not sock.exists()
    finally:
        if proc.poll() is None:  # never leak a helper process from a failed run
            proc.kill()
            proc.communicate(timeout=10)
