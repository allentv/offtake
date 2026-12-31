"""Local dev proxy: AF_UNIX forwarding agent + stack endpoint resolution (add-dev-proxy D3/D4).

``offtake dev up`` serves plain HTTP on an owner-restricted unix socket —
directory 0700, socket 0600, never a TCP listener — and forwards every
request verbatim to the upstream stack, so the OS user boundary is the
whole authorization story on this hop. ``resolve_endpoint`` implements the
one documented precedence (flag > ``OFFTAKE_ENDPOINT`` > live proxy >
none), and ``install_transport`` teaches urllib the ``unix://`` scheme so
existing ``urlopen`` call sites work unchanged.
"""

from __future__ import annotations

import functools
import http.client
import json
import logging
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

log = logging.getLogger(__name__)

PROXY_SOCKET_NAME = "proxy.sock"
PROXY_SOCKET_ENV = "OFFTAKE_PROXY_SOCKET"
UPSTREAM_ENV = "OFFTAKE_UPSTREAM"
DEFAULT_UPSTREAM = "http://localhost:8080"
ENDPOINT_ENV = "OFFTAKE_ENDPOINT"
DEV_STATE_DIR_ENV = "OFFTAKE_DEV_STATE_DIR"
DEFAULT_DEV_STATE_DIR = "~/.local/state/offtake/dev"

PROBE_TIMEOUT_S = 0.25
UPSTREAM_TIMEOUT_S = 10.0

# Response headers that describe a single hop and never relay (RFC 9110 §7.6.1).
_HOP_BY_HOP = frozenset({"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade"})


class _UpstreamError(Exception):
    """The upstream stack could not be reached or answered unusably."""


def dev_state_dir() -> Path:
    """Dev state directory: ``OFFTAKE_DEV_STATE_DIR`` or ``~/.local/state/offtake/dev``."""
    raw = os.environ.get(DEV_STATE_DIR_ENV)
    return Path(raw).expanduser() if raw else Path(DEFAULT_DEV_STATE_DIR).expanduser()


def socket_path() -> Path:
    """Proxy socket: an absolute ``OFFTAKE_PROXY_SOCKET`` wins over ``<dev state dir>/proxy.sock``."""
    override = os.environ.get(PROXY_SOCKET_ENV)
    if override:
        expanded = Path(override).expanduser()
        if expanded.is_absolute():
            return expanded
        # Relative overrides are ambiguous (cwd at resolve time?) and win
        # nothing: the contract only lets an absolute path beat the default.
        log.debug("ignoring relative %s=%r", PROXY_SOCKET_ENV, override)
    return dev_state_dir() / PROXY_SOCKET_NAME


def probe(path: Path | None = None, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """True iff an AF_UNIX connect to *path* succeeds within *timeout*; any error means not live."""
    target = str(path if path is not None else socket_path())
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(target)
        return True
    except OSError:
        return False


def resolve_endpoint(flag: str | None) -> str | None:
    """Resolve the stack endpoint: explicit flag > ``OFFTAKE_ENDPOINT`` > live proxy > ``None`` (D4).

    A live proxy resolves to ``unix://`` plus the percent-encoded absolute
    socket path, so callers compose ``f"{endpoint}/api/..."`` and ``urlsplit``
    yields the socket as netloc and ``/api/...`` as the path. Never raises:
    with no endpoint, stack-backed paths are simply skipped.
    """
    try:
        if flag:
            return flag
        from_env = os.environ.get(ENDPOINT_ENV)
        if from_env:
            return from_env
        path = socket_path()
        if probe(path):
            return "unix://" + urllib.parse.quote(str(path), safe="")
    except Exception:  # resolution must never fail a subcommand
        log.debug("endpoint resolution failed", exc_info=True)
    return None


# stdlib's private "inherit the process-wide default timeout" marker (sock.settimeout rejects it).
# pyrefly: ignore[missing-attribute]
_DEFAULT_TIMEOUT = socket._GLOBAL_DEFAULT_TIMEOUT


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that reaches its peer over AF_UNIX instead of TCP."""

    def __init__(self, host: str, timeout: Any = _DEFAULT_TIMEOUT, sock_path: str = "") -> None:
        super().__init__(host, timeout=timeout)
        self.sock_path = sock_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not _DEFAULT_TIMEOUT:
            sock.settimeout(self.timeout)
        try:
            sock.connect(self.sock_path)
        except BaseException:
            sock.close()
            raise
        self.sock = sock


class _UnixURLHandler(urllib.request.AbstractHTTPHandler):
    """urllib handler for ``unix://<percent-encoded-socket><path>`` URLs (D3 client side).

    OpenerDirector dispatches by scheme: ``unix_open`` opens the request,
    ``unix_response`` runs the same non-2xx policy as HTTPErrorProcessor so
    ``urllib.error.HTTPError`` still raises with a readable body (that is how
    callers read the 401 JSON envelope).
    """

    def unix_request(self, req: urllib.request.Request) -> urllib.request.Request:
        # process_request stage: without this, do_request_ would stamp the
        # percent-encoded socket path in as Host.
        if not req.has_header("Host"):
            req.add_unredirected_header("Host", "localhost")
        self.do_request_(req)
        return req

    def unix_open(self, req: urllib.request.Request) -> Any:
        parts = urllib.parse.urlsplit(req.full_url)
        sock_path = urllib.parse.unquote(parts.netloc)
        if not sock_path:
            raise urllib.error.URLError(f"unix URL carries no socket path: {req.full_url}")
        http_class = functools.partial(_UnixHTTPConnection, sock_path=sock_path)
        return self.do_open(http_class, req)

    def unix_response(self, req: urllib.request.Request, response: Any) -> Any:
        code, msg, hdrs = response.code, response.msg, response.info()
        if not (200 <= code < 300):
            # Same call HTTPErrorProcessor makes: the default handler raises
            # HTTPError(url, code, msg, hdrs, fp=response), so e.read() works.
            response = self.parent.error("http", req, response, code, msg, hdrs)
        return response


_transport_installed = False


def install_transport() -> None:
    """Make ``urllib.request.urlopen`` understand ``unix://`` URLs; idempotent."""
    global _transport_installed
    if _transport_installed:
        return
    urllib.request.install_opener(urllib.request.build_opener(_UnixURLHandler()))
    _transport_installed = True


class _ProxyServer(ThreadingHTTPServer):
    """Threading HTTP server on AF_UNIX: stale socket replaced, 0600 after bind, unlinked on close."""

    address_family = socket.AF_UNIX
    daemon_threads = True

    def __init__(self, server_address: str | Path, handler: type[BaseHTTPRequestHandler], upstream: str) -> None:
        self.upstream = upstream
        self.socket_path = str(server_address)
        super().__init__(self.socket_path, handler)  # type: ignore[arg-type]

    def server_bind(self) -> None:
        # Replace a stale socket file (or an inert leftover from a crash);
        # a live agent holding this path is a user error, not a silent queue.
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        self.socket.bind(self.socket_path)
        # Same-UID boundary: the OS refuses other users' connects at 0600.
        os.chmod(self.socket_path, 0o600)
        self.server_address = self.socket.getsockname()
        # HTTPServer.server_bind would index into this path string as (host, port).
        self.server_name = "localhost"
        self.server_port = 0

    def server_close(self) -> None:
        super().server_close()
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass


class _ProxyHandler(BaseHTTPRequestHandler):
    """Forward one request verbatim upstream; failures map to the uniform 502 envelope."""

    def _dispatch(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        try:
            status, reason, headers, payload = self._forward(body)
        except _UpstreamError as exc:
            status, reason = 502, "Bad Gateway"
            headers = [("Content-Type", "application/json")]
            payload = json.dumps({"error": {"code": "upstream_error", "message": str(exc)}}).encode("utf-8")
        self._relay(status, reason, headers, payload)

    def _forward(self, body: bytes) -> tuple[int, str, list[tuple[str, str]], bytes]:
        server = cast(_ProxyServer, self.server)
        parts = urllib.parse.urlsplit(server.upstream)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise _UpstreamError(f"invalid upstream URL: {server.upstream!r}")
        conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(parts.netloc, timeout=UPSTREAM_TIMEOUT_S)
        try:
            # Method, path+query, body, and every incoming header go through unchanged.
            conn.request(self.command, self.path, body=body or None, headers=dict(self.headers))
            response = conn.getresponse()
            payload = response.read()
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise _UpstreamError(f"upstream {server.upstream} unreachable: {exc}") from exc
        finally:
            conn.close()
        return response.status, response.reason or "", response.getheaders(), payload

    def _relay(self, status: int, reason: str, headers: list[tuple[str, str]], payload: bytes) -> None:
        self.send_response_only(status, reason)
        forwarded_length = False
        for name, value in headers:
            lowered = name.lower()
            if lowered in _HOP_BY_HOP or lowered.startswith("proxy-"):
                continue
            if lowered == "content-length":
                forwarded_length = True
            self.send_header(name, value)
        if not forwarded_length:
            # The body was read in full, so we own the framing when upstream
            # used chunked/close-delimited encoding (its Transfer-Encoding is stripped).
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    # AF_UNIX gives client_address as a str, possibly "": never index it.
    def address_string(self) -> str:
        return "unix"

    def log_message(self, format: str, *args: Any) -> None:  # parameter name matches the stdlib signature
        log.debug("%s - %s", self.address_string(), format % args)

    def do_GET(self) -> None:
        self._dispatch()

    do_POST = do_PUT = do_DELETE = do_GET


def run_agent(upstream: str, socket: Path | None = None) -> int:
    """Serve the forwarding agent until Ctrl-C, then unlink the socket and return 0 (EXIT_OK)."""
    path = socket if socket is not None else socket_path()
    # mode applies to the leaf we create: state dir 0700, pre-existing dirs untouched.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    server = _ProxyServer(path, _ProxyHandler, upstream)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()  # closes the socket and unlinks the file
    return 0
