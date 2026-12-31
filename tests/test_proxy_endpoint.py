"""Endpoint resolution precedence (add-dev-proxy task 6.1, design D4):
flag > OFFTAKE_ENDPOINT > live proxy > none, plus the OFFTAKE_PROXY_SOCKET
socket-path override. Resolution never raises."""

from __future__ import annotations

import socket
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

import pytest

from offtake import proxy


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (proxy.ENDPOINT_ENV, proxy.PROXY_SOCKET_ENV, proxy.DEV_STATE_DIR_ENV):
        monkeypatch.delenv(name, raising=False)


def _listening(path: Path) -> socket.socket:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen(4)
    return sock


@pytest.fixture()
def live_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A live listener at the default socket location — the third precedence tier."""
    path = tmp_path / "dev" / "proxy.sock"
    sock = _listening(path)
    monkeypatch.setenv(proxy.DEV_STATE_DIR_ENV, str(path.parent))
    try:
        yield path
    finally:
        sock.close()


@pytest.fixture()
def no_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Nothing configured: the default state dir holds no socket."""
    dev_dir = tmp_path / "absent"
    monkeypatch.setenv(proxy.DEV_STATE_DIR_ENV, str(dev_dir))
    return dev_dir / proxy.PROXY_SOCKET_NAME


def test_flag_beats_environment_and_live_proxy(live_proxy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "https://env.example")
    assert proxy.resolve_endpoint("https://flag.example") == "https://flag.example"


def test_environment_beats_live_proxy(live_proxy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "https://env.example")
    assert proxy.resolve_endpoint(None) == "https://env.example"


def test_live_proxy_resolves_to_percent_encoded_unix_url(live_proxy: Path) -> None:
    endpoint = proxy.resolve_endpoint(None)
    assert endpoint is not None
    assert endpoint.startswith("unix://")
    parts = urllib.parse.urlsplit(endpoint + "/api/v1/runs?pr=7")
    assert parts.scheme == "unix"
    assert parts.netloc == urllib.parse.quote(str(live_proxy), safe="")
    assert parts.path == "/api/v1/runs"
    assert parts.query == "pr=7"


def test_nothing_configured_resolves_to_none(no_proxy: Path) -> None:
    assert not no_proxy.exists()
    assert proxy.resolve_endpoint(None) is None


def test_resolve_endpoint_never_raises(no_proxy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(proxy, "probe", _boom)
    assert proxy.resolve_endpoint(None) is None


def test_absolute_socket_env_override_beats_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both tiers configured; the absolute override wins.
    monkeypatch.setenv(proxy.DEV_STATE_DIR_ENV, str(tmp_path / "dev"))
    path = tmp_path / "custom" / "agent.sock"
    monkeypatch.setenv(proxy.PROXY_SOCKET_ENV, str(path))
    sock = _listening(path)
    try:
        assert proxy.socket_path() == path
        assert proxy.resolve_endpoint(None) == "unix://" + urllib.parse.quote(str(path), safe="")
    finally:
        sock.close()


def test_relative_socket_env_falls_back_to_state_dir(no_proxy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Only an absolute OFFTAKE_PROXY_SOCKET wins over the state-dir default.
    monkeypatch.setenv(proxy.PROXY_SOCKET_ENV, "relative/proxy.sock")
    assert proxy.socket_path() == no_proxy
    assert proxy.resolve_endpoint(None) is None


def test_probe_reports_live_missing_and_non_socket(tmp_path: Path, live_proxy: Path) -> None:
    assert proxy.probe(live_proxy) is True
    assert proxy.probe(tmp_path / "dev" / "absent.sock") is False
    regular = tmp_path / "not-a-socket"
    regular.write_text("x")
    assert proxy.probe(regular) is False
    assert proxy.probe(tmp_path) is False  # directory: connect fails, reported as not live
