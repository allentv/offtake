"""AF_UNIX forwarding agent (add-dev-proxy task 5.1): socket lockdown, verbatim
pass-through, upstream failure mapping onto the JSON envelope, and the
``unix://`` urllib transport over a real agent socket."""

from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from offtake import proxy
from offtake.proxy import _ProxyHandler, _ProxyServer, install_transport, run_agent

TIMEOUT = 5.0


@dataclass
class _Forward:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


class _Upstream(ThreadingHTTPServer):
    """In-process upstream on 127.0.0.1:0 recording every forwarded request."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _UpstreamHandler)
        self.captures: list[_Forward] = []
        self.reply_status = 200
        self.reply_body = b"pong"
        self.reply_headers: list[tuple[str, str]] = [("X-Upstream", "yes")]


class _UpstreamHandler(BaseHTTPRequestHandler):
    def _serve(self) -> None:
        server = cast(_Upstream, self.server)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        server.captures.append(_Forward(self.command, self.path, dict(self.headers), body))
        chunked = any(name.lower() == "transfer-encoding" for name, _ in server.reply_headers)
        self.send_response(server.reply_status)
        for name, value in server.reply_headers:
            self.send_header(name, value)
        if chunked:
            # Real chunked framing so http.client parses the upstream side.
            self.end_headers()
            self.wfile.write(f"{len(server.reply_body):x}\r\n".encode() + server.reply_body + b"\r\n0\r\n\r\n")
        else:
            self.send_header("Content-Length", str(len(server.reply_body)))
            self.end_headers()
            self.wfile.write(server.reply_body)

    do_GET = do_POST = do_PUT = do_DELETE = _serve

    def log_message(self, format: str, *args: Any) -> None:  # parameter name matches the stdlib signature
        pass


@pytest.fixture()
def upstream() -> Iterator[_Upstream]:
    server = _Upstream()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=TIMEOUT)


def _start(server: _ProxyServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def _stop(server: _ProxyServer, thread: threading.Thread) -> None:
    server.shutdown()
    thread.join(timeout=TIMEOUT)
    assert not thread.is_alive()
    server.server_close()


def _spawn_agent(sock_path: Path, upstream_url: str) -> tuple[_ProxyServer, threading.Thread]:
    """run_agent in a thread, capturing the server it constructs so tests can shut it down."""
    created: list[_ProxyServer] = []

    class _Capture(_ProxyServer):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            created.append(self)

    original = proxy._ProxyServer
    proxy._ProxyServer = _Capture
    try:
        thread = threading.Thread(target=run_agent, kwargs={"upstream": upstream_url, "socket": sock_path}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not created and time.monotonic() < deadline:
            time.sleep(0.01)
        assert created, "run_agent never constructed its server"
        return created[0], thread
    finally:
        proxy._ProxyServer = original


def _upstream_url(upstream: _Upstream) -> str:
    return f"http://127.0.0.1:{upstream.server_port}"


@pytest.fixture()
def agent(tmp_path: Path, upstream: _Upstream) -> Iterator[SimpleNamespace]:
    sock_path = tmp_path / "dev" / "proxy.sock"
    sock_path.parent.mkdir(mode=0o700)
    server = _ProxyServer(sock_path, _ProxyHandler, _upstream_url(upstream))
    thread = _start(server)
    try:
        yield SimpleNamespace(socket=sock_path, server=server, thread=thread)
    finally:
        _stop(server, thread)


def _raw_request(sock_path: Path, method: str, target: str, headers: dict[str, str], body: bytes = b"") -> bytes:
    """Minimal HTTP/1.1 client over the unix socket; Connection: close ends the read."""
    lines = [f"{method} {target} HTTP/1.1"]
    lines += [f"{name}: {value}" for name, value in {**headers, "Connection": "close"}.items()]
    if body:
        lines.append(f"Content-Length: {len(body)}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(str(sock_path))
        client.sendall(request)
        chunks: list[bytes] = []
        while True:
            data = client.recv(65536)
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks)


def _parse_response(raw: bytes) -> tuple[int, dict[str, str], bytes]:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = int(lines[0].split(b" ")[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.decode("latin-1").partition(":")
        headers[name.strip()] = value.strip()
    return status, headers, body


def test_run_agent_socket_permissions_and_clean_shutdown(tmp_path: Path, upstream: _Upstream) -> None:
    """Socket 0600 inside a 0700 state dir. Same-UID-only access is the OS
    enforcing that mode — 0600 is exactly what we assert here."""
    sock_path = tmp_path / "state" / "proxy.sock"
    server, thread = _spawn_agent(sock_path, _upstream_url(upstream))

    sock_mode = stat.S_IMODE(os.stat(sock_path).st_mode)
    assert stat.S_ISSOCK(os.stat(sock_path).st_mode)
    assert sock_mode == 0o600
    assert stat.S_IMODE(os.stat(sock_path.parent).st_mode) == 0o700
    assert server.socket.family == socket.AF_UNIX  # no TCP listener, ever

    server.shutdown()
    thread.join(timeout=TIMEOUT)
    assert not thread.is_alive()
    assert not sock_path.exists()  # run_agent's own shutdown path unlinked it


def test_stale_socket_file_is_replaced_on_start(tmp_path: Path, upstream: _Upstream) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    stale = state_dir / "proxy.sock"
    stale.write_text("left over from a crash")
    server, thread = _spawn_agent(stale, _upstream_url(upstream))

    assert stat.S_ISSOCK(os.stat(stale).st_mode)
    assert proxy.probe(stale)  # the replacement socket actually accepts

    server.shutdown()
    thread.join(timeout=TIMEOUT)
    assert not thread.is_alive()
    assert not stale.exists()


def test_requests_forward_verbatim_and_response_relayed(agent: SimpleNamespace, upstream: _Upstream) -> None:
    upstream.reply_status = 201
    upstream.reply_body = b'{"created": true}'
    upstream.reply_headers = [("X-Upstream", "yes"), ("Content-Type", "application/json")]
    sent = {
        "Host": "localhost",
        "X-Offtake-Device-Id": "device-123",
        "X-Offtake-Device-Auth": "eyJhbGciOiJSUzI1NiJ9.c2lnbg.signature",
        "Authorization": "Bearer abc.def",
        "Cookie": "session=cookie-value",
        "Content-Type": "application/json",
    }
    body = b'{"pr": 42}'
    raw = _raw_request(agent.socket, "POST", "/api/v1/runs?pr=42&label=a%20b", sent, body)
    status, headers, payload = _parse_response(raw)

    assert status == 201
    assert payload == upstream.reply_body
    assert headers["X-Upstream"] == "yes"
    assert headers["Content-Type"] == "application/json"

    capture = upstream.captures[-1]
    assert capture.method == "POST"
    assert capture.path == "/api/v1/runs?pr=42&label=a%20b"
    assert capture.body == body
    for name, value in sent.items():
        assert capture.headers[name] == value, f"header {name} was not forwarded unchanged"


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_every_supported_method_is_forwarded(agent: SimpleNamespace, upstream: _Upstream, method: str) -> None:
    raw = _raw_request(agent.socket, method, "/api/things/7", {"Host": "localhost"})
    status, _, _ = _parse_response(raw)
    assert status == upstream.reply_status
    assert upstream.captures[-1].method == method


def test_upstream_refused_returns_502_envelope(tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserver:
        reserver.bind(("127.0.0.1", 0))
        dead_port = reserver.getsockname()[1]
    sock_path = tmp_path / "dev" / "proxy.sock"
    sock_path.parent.mkdir(mode=0o700)
    server = _ProxyServer(sock_path, _ProxyHandler, f"http://127.0.0.1:{dead_port}")
    thread = _start(server)
    try:
        status, headers, body = _parse_response(_raw_request(sock_path, "GET", "/api/version", {"Host": "localhost"}))
        assert status == 502
        assert headers["Content-Type"] == "application/json"
        envelope = json.loads(body)
        assert envelope["error"]["code"] == "upstream_error"
        assert envelope["error"]["message"]
    finally:
        _stop(server, thread)


def test_hop_by_hop_response_headers_are_stripped(agent: SimpleNamespace, upstream: _Upstream) -> None:
    upstream.reply_body = b"chunked-payload"
    upstream.reply_headers = [
        ("Transfer-Encoding", "chunked"),
        ("Connection", "keep-alive"),
        ("Keep-Alive", "timeout=5"),
        ("Proxy-Agent", "leaky"),
        ("TE", "trailers"),
        ("Trailer", "X-Upload-Checksum"),
        ("Upgrade", "websocket"),
        ("X-Kept", "value"),
    ]
    status, headers, body = _parse_response(_raw_request(agent.socket, "GET", "/api/x", {"Host": "localhost"}))
    assert status == 200
    assert body == b"chunked-payload"
    assert headers["X-Kept"] == "value"
    for name in ("Connection", "Keep-Alive", "Transfer-Encoding", "Proxy-Agent", "TE", "Trailer", "Upgrade"):
        assert name not in headers, f"{name} is hop-by-hop and must not be relayed"


def _endpoint(sock_path: Path) -> str:
    return "unix://" + urllib.parse.quote(str(sock_path), safe="")


def test_urllib_transport_relays_2xx(agent: SimpleNamespace, upstream: _Upstream) -> None:
    install_transport()
    install_transport()  # idempotent: second call is a no-op
    request = urllib.request.Request(
        _endpoint(agent.socket) + "/api/ping?q=1",
        headers={"X-Offtake-Device-Id": "device-1"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        assert response.status == 200
        assert response.code == 200
        assert response.msg
        assert response.info().get("X-Upstream") == "yes"
        assert response.read() == upstream.reply_body
    capture = upstream.captures[-1]
    assert capture.method == "GET"
    assert capture.path == "/api/ping?q=1"
    assert capture.headers["X-Offtake-Device-Id"] == "device-1"
    assert capture.headers["Host"] == "localhost"


def test_urllib_transport_http_error_keeps_envelope_readable(agent: SimpleNamespace, upstream: _Upstream) -> None:
    install_transport()
    envelope = {"error": {"code": "unauthorized", "message": "authentication required"}}
    upstream.reply_status = 401
    upstream.reply_body = json.dumps(envelope).encode()
    upstream.reply_headers = [("Content-Type", "application/json")]
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(_endpoint(agent.socket) + "/api/auth/whoami", timeout=TIMEOUT)
    error = excinfo.value
    assert error.code == 401
    assert error.info().get("Content-Type") == "application/json"  # pyrefly: ignore[deprecated]
    assert json.loads(error.read()) == envelope
