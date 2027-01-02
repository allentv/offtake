"""Dev-proxy CLI wiring (add-dev-proxy): endpoint resolution, dev/doctor commands,
clean agent shutdown (tasks 4.2 wiring, 5.2, 6.1, 7.2 wiring)."""

from __future__ import annotations

import argparse
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from offtake import cli, deviceauth, devstate, profiles, proxy

STATE_DIR_ENV = deviceauth.DEV_STATE_DIR_ENV


@pytest.fixture(autouse=True)
def _clean_endpoint_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ambient endpoint/token/dev-state: resolution must be observable per test."""
    for var in (
        cli.API_URL_ENV,
        proxy.ENDPOINT_ENV,
        proxy.PROXY_SOCKET_ENV,
        proxy.UPSTREAM_ENV,
        cli.TOKEN_ENV,
        STATE_DIR_ENV,
        profiles.DEV_USER_ENV,
    ):
        monkeypatch.delenv(var, raising=False)


def _parsed(argv: list[str]) -> argparse.Namespace:
    return cli.build_parser().parse_args(argv)


def _apply(args: argparse.Namespace) -> argparse.Namespace:
    return cli._apply_endpoint_resolution(args)


# --- 6.1: precedence tiers, all through main()'s one resolution helper ------


def test_endpoint_flag_beats_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://env-stack:8080")
    args = _apply(_parsed(["ci", "run", "--pr", "1", "--endpoint", "http://flag-stack:8080"]))
    assert args.endpoint == "http://flag-stack:8080"
    assert args.api_url == "http://flag-stack:8080"


def test_environment_beats_live_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://env-stack:8080")
    monkeypatch.setattr(proxy, "probe", lambda *a, **k: True)
    args = _apply(_parsed(["ci", "run", "--pr", "1"]))
    assert args.endpoint == "http://env-stack:8080"
    assert args.api_url == "http://env-stack:8080"


def test_live_proxy_resolves_to_unix_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "probe", lambda *a, **k: True)
    args = _apply(_parsed(["ci", "build"]))
    assert args.endpoint is not None
    assert args.endpoint.startswith("unix://")
    assert args.api_url == args.endpoint


def test_nothing_configured_keeps_today_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "probe", lambda *a, **k: False)
    args = _apply(_parsed(["ci", "run", "--pr", "1"]))
    assert args.endpoint is None
    assert args.api_url == cli.DEFAULT_API_URL  # byte-identical to pre-change behavior


def test_api_url_flag_outranks_every_endpoint_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://env-stack:8080")
    monkeypatch.setenv(cli.API_URL_ENV, "http://wrong.test")
    args = _apply(_parsed(["ci", "run", "--pr", "1", "--api-url", "http://direct:9090"]))
    assert args.api_url == "http://direct:9090"
    assert args.endpoint == "http://env-stack:8080"  # resolution still ran


def test_api_url_env_outranks_resolved_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cli.API_URL_ENV, "http://ci-direct:8080")
    monkeypatch.setattr(proxy, "probe", lambda *a, **k: True)
    args = _apply(_parsed(["artifacts", "push"]))
    assert args.api_url == "http://ci-direct:8080"


def test_resolution_never_raises_and_leaves_local_subcommands_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(*_args, **_kwargs):  # probe blow-up seam: resolution must swallow it
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(proxy, "probe", explode)
    args = _apply(_parsed(["docs", "build"]))  # no api_url attribute at all
    assert args.endpoint is None
    assert not hasattr(args, "api_url") or args.api_url is not None


def test_unix_endpoint_installs_the_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "unix://%2Ftmp%2Fno-such.sock")
    installed: list[bool] = []
    monkeypatch.setattr(proxy, "install_transport", lambda: installed.append(True))
    _apply(_parsed(["ci", "run", "--pr", "1"]))
    assert installed == [True]


# --- 4.2 wiring / endpoint consumed by `dev login` --------------------------


def _free_loopback_port() -> int:
    import socket as socket_mod

    with socket_mod.socket(socket_mod.AF_INET, socket_mod.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_dev_login_env_endpoint_reaches_the_flow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "dev"))
    monkeypatch.setenv(proxy.ENDPOINT_ENV, f"http://127.0.0.1:{_free_loopback_port()}")
    assert cli.main(["dev", "login"]) == cli.EXIT_CONFIG
    err = capsys.readouterr().err
    assert "unreachable" in err  # an endpoint WAS resolved and used
    assert "no stack endpoint resolved" not in err


def test_dev_login_flag_endpoint_reaches_the_flow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "dev"))
    assert cli.main(["dev", "login", "--endpoint", f"http://127.0.0.1:{_free_loopback_port()}"]) == cli.EXIT_CONFIG
    assert "unreachable" in capsys.readouterr().err


def test_dev_login_without_any_endpoint_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(proxy, "probe", lambda *a, **k: False)
    assert cli.main(["dev", "login"]) == cli.EXIT_CONFIG
    assert "no stack endpoint resolved" in capsys.readouterr().err


# --- 3.1/6.1: stack-bound calls carry the device signature ------------------


def _identity_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict:
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "dev"))
    device = devstate.ensure_device()
    devstate.save_identity(
        {
            "device_id": device["device_id"],
            "subject": "alice",
            "endpoint": "http://stack:8080",
            "public_key": device["public_key"],
        }
    )
    return device


def test_stack_headers_sign_with_the_local_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    device = _identity_fixture(monkeypatch, tmp_path)
    url = "http://stack:8080/api/jobs?limit=1"
    headers = cli._stack_headers("GET", url)
    assert headers[deviceauth.DEVICE_ID_HEADER] == device["device_id"]
    # End-to-end round trip: what the CLI signs, the server verifies.
    assert (
        deviceauth.verify_request(headers, "GET", url, None, device["public_key"]) == device["device_id"]
    )
    assert "Authorization" not in headers


def test_stack_headers_bearer_token_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _identity_fixture(monkeypatch, tmp_path)
    monkeypatch.setenv(cli.TOKEN_ENV, "tok")
    headers = cli._stack_headers("POST", "http://stack:8080/api/ci/runs", b"{}")
    assert headers == {"Authorization": "Bearer tok"}


def test_stack_headers_empty_without_identity_and_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert cli._stack_headers("GET", "http://stack:8080/api/jobs") == {}


# --- 5.2 / 7.2 wiring: parser surface and command dispatch ------------------


@pytest.mark.parametrize(
    ("argv", "needle"),
    [
        (["dev", "--help"], "login"),
        (["dev", "login", "--help"], "--endpoint"),
        (["dev", "up", "--help"], "--upstream"),
        (["doctor", "--help"], "--project"),
    ],
)
def test_help_renders(argv: list[str], needle: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.build_parser().parse_args([*argv])
    assert raised.value.code == 0
    assert needle in capsys.readouterr().out


def test_dev_up_passes_upstream_through(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(cli.proxy, "run_agent", lambda upstream: seen.append(upstream) or 0)
    assert cli.main(["dev", "up", "--upstream", "http://stack:8080"]) == 0
    assert seen == ["http://stack:8080"]


def test_dev_up_upstream_defaults_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.UPSTREAM_ENV, "http://from-env:9000")
    seen: list[str] = []
    monkeypatch.setattr(cli.proxy, "run_agent", lambda upstream: seen.append(upstream) or 0)
    assert cli.main(["dev", "up"]) == 0
    assert seen == ["http://from-env:9000"]


def test_doctor_command_wires_endpoint_project_and_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}

    def fake(endpoint, *, project, http, run_cmd=None, out=None):
        seen.update(endpoint=endpoint, project=project, http=http)
        return 0

    monkeypatch.setattr(cli.doctor, "run_doctor", fake)
    assert cli.main(["doctor", "--endpoint", "http://stack:8080", "--project", str(tmp_path)]) == 0
    assert seen == {
        "endpoint": "http://stack:8080",
        "project": tmp_path,
        "http": cli._http_json,
    }


# --- 5.2: Ctrl-C shuts the agent down and removes the socket ----------------


def test_dev_up_sigint_exits_zero_and_removes_the_socket(tmp_path: Path) -> None:
    state = tmp_path / "dev"
    env = {**os.environ, STATE_DIR_ENV: str(state)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "offtake.cli", "dev", "up"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    socket_file = state / "proxy.sock"
    try:
        deadline = time.monotonic() + 20
        while not socket_file.exists():
            assert time.monotonic() < deadline, "proxy socket never appeared"
            assert proc.poll() is None, "dev up exited early"
            time.sleep(0.05)
        assert stat.S_IMODE(socket_file.stat().st_mode) == 0o600
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=20) == 0  # no process outlives the command
        assert not socket_file.exists()
    finally:
        if proc.poll() is None:  # never leak a helper process from a failed run
            proc.kill()
            proc.wait(timeout=10)
