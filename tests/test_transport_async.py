"""Offline integration tests for the local proxy middleware.

A local ``http.server`` plays the origin and a tiny socket server plays an
authenticated upstream proxy; no external network is touched.
"""

import base64
import http.client
import http.server
import socket
import threading
import time

from collections.abc import Callable, Iterator

import pytest

from src.utils.proxy import AsyncTransport


class _OriginHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = f"path={self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def _address(server: http.server.ThreadingHTTPServer) -> tuple[str, int]:
    address = server.server_address
    return str(address[0]), int(address[1])


@pytest.fixture
def origin() -> Iterator[http.server.ThreadingHTTPServer]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OriginHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def transport() -> Iterator[AsyncTransport]:
    instance = AsyncTransport(port=0)
    instance.start()
    yield instance
    instance.stop()


def test_plain_http_is_forwarded_to_origin(
    origin: http.server.ThreadingHTTPServer, transport: AsyncTransport
) -> None:
    host, port = _address(origin)
    connection = http.client.HTTPConnection("127.0.0.1", transport.port, timeout=5)
    connection.request("GET", f"http://{host}:{port}/hello")
    response = connection.getresponse()
    assert response.status == 200
    assert response.read() == b"path=/hello"


def test_connect_tunnel_reaches_origin(
    origin: http.server.ThreadingHTTPServer, transport: AsyncTransport
) -> None:
    host, port = _address(origin)
    connection = http.client.HTTPConnection("127.0.0.1", transport.port, timeout=5)
    connection.set_tunnel(host, port)
    connection.request("GET", "/tunnel")
    response = connection.getresponse()
    assert response.status == 200
    assert response.read() == b"path=/tunnel"


def test_check_upstream_uses_the_proxy(
    origin: http.server.ThreadingHTTPServer, transport: AsyncTransport
) -> None:
    host, port = _address(origin)
    assert transport.check_upstream(host, port, timeout=5)


def _start_auth_upstream(
    expected_auth: bytes,
) -> tuple[str, int, Callable[[], None]]:
    """Minimal upstream proxy: 200 when the auth header is present, 407 otherwise."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except OSError:
                break
            try:
                data = connection.recv(4096)
                if expected_auth in data:
                    connection.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                else:
                    connection.sendall(
                        b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"
                    )
                time.sleep(0.05)
            finally:
                connection.close()

    threading.Thread(target=serve, daemon=True).start()
    address = server.getsockname()

    def shutdown() -> None:
        stop.set()
        server.close()

    return str(address[0]), int(address[1]), shutdown


def test_http_upstream_receives_proxy_authorization() -> None:
    expected = b"Proxy-Authorization: Basic " + base64.b64encode(b"alice:secret")
    host, port, shutdown = _start_auth_upstream(expected)
    transport = AsyncTransport(
        port=0,
        upstream_host=host,
        upstream_port=port,
        username="alice",
        password="secret",  # noqa: S106 - test fixture, not a secret
    )
    transport.start()
    try:
        assert transport.check_upstream("example.com", 443, timeout=5)
    finally:
        transport.stop()
        shutdown()


def test_http_upstream_rejects_bad_credentials() -> None:
    expected = b"Proxy-Authorization: Basic " + base64.b64encode(b"alice:secret")
    host, port, shutdown = _start_auth_upstream(expected)
    transport = AsyncTransport(
        port=0,
        upstream_host=host,
        upstream_port=port,
        username="alice",
        password="wrong",  # noqa: S106 - test fixture, not a secret
    )
    transport.start()
    try:
        assert not transport.check_upstream("example.com", 443, timeout=5)
    finally:
        transport.stop()
        shutdown()
