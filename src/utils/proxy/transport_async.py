"""Local forward proxy middleware: Chrome -> this server -> authenticated upstream.

Chrome cannot put proxy credentials in ``--proxy-server``, so it points at this
middleware on ``127.0.0.1`` and the middleware adds ``Proxy-Authorization`` for
an HTTP upstream or performs SOCKS5 username/password auth for a SOCKS5
upstream. With no upstream configured it dials the target directly.

Server side it accepts HTTP CONNECT (HTTPS), absolute-form plain HTTP and
no-auth SOCKS5, so Chrome can treat it as either an HTTP or a SOCKS5 proxy.
The server runs on a dedicated thread; ``start()`` returns once it is listening.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import socket
import struct
import threading

from loguru import logger

from src.consts import ProxyProtocol
from src.utils.proxy.protocol import (
    ATYP_DOMAIN,
    ATYP_IPV4,
    ATYP_IPV6,
    CMD_CONNECT,
    METHOD_NO_AUTH,
    METHOD_USER_PASS,
    REP_SUCCESS,
    basic_auth_b64,
    http_build_connect,
    http_extract_host_port,
    http_is_connect,
    http_parse_connect_first_line,
    http_rewrite_to_path_only,
    socks5_auth,
    socks5_connect_failure,
    socks5_connect_request,
    socks5_connect_request_ipv4,
    socks5_connect_request_ipv6,
    socks5_connect_response,
    socks5_decode_addr,
    socks5_greeting,
    socks5_method_selection,
    socks5_parse_auth,
    socks5_parse_client_request,
    socks5_parse_connect,
    socks5_parse_method,
)


_HEADER_LIMIT = 65536
_HANDSHAKE_TIMEOUT = 30.0
_CONNECT_TIMEOUT = 30.0
_MAX_429_RETRIES = 3


class ProxyError(Exception):
    """The proxy middleware could not start or reach the upstream proxy."""


class AsyncTransport:
    """Async proxy server exposed through a small synchronous API."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        upstream_host: str = "",
        upstream_port: int = 0,
        upstream_protocol: str = ProxyProtocol.HTTP.value,
        username: str = "",
        password: str = "",
    ) -> None:
        self.host = host
        self.port = port
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.upstream_protocol = upstream_protocol
        self.username = username
        self.password = password

        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._server: asyncio.AbstractServer | None = None
        self._start_error: Exception | None = None

    # ------------------------------------------------------------------
    # Sync lifecycle
    # ------------------------------------------------------------------

    @property
    def has_upstream(self) -> bool:
        return bool(self.upstream_host and self.upstream_port)

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the server on a thread and return once it is listening."""
        if self._thread is not None:
            return
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(
            target=self._thread_main, name="proxy-transport", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise ProxyError("proxy server did not start within 10s")
        if self._start_error is not None:
            raise ProxyError("proxy server failed to start") from self._start_error
        logger.info(f"Proxy middleware ready on {self.host}:{self.port}")

    def stop(self) -> None:
        """Ask the loop to shut down and join the server thread."""
        loop = self._loop
        stop_event = self._stop_event
        if loop is not None and stop_event is not None:
            loop.call_soon_threadsafe(stop_event.set)
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None
        self._loop = None
        self._stop_event = None

    def restart(self) -> None:
        """Stop and start again (used when the upstream drops a session)."""
        self.stop()
        self.start()

    def check_upstream(
        self,
        target_host: str = "1.1.1.1",
        target_port: int = 443,
        *,
        timeout: float = 5.0,
    ) -> bool:
        """Open a CONNECT through this proxy to verify it can reach the target."""
        loop = self._loop
        if loop is None or not self.is_alive:
            return False
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._check_upstream(target_host, target_port, timeout), loop
            )
            return bool(future.result(timeout=timeout + 2))
        except (TimeoutError, ProxyError, OSError, RuntimeError):
            return False

    # ------------------------------------------------------------------
    # Async server lifecycle
    # ------------------------------------------------------------------

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:  # noqa: BLE001 - reported through start()
            self._start_error = exc
            self._ready.set()

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._server = await asyncio.start_server(
            self._handle_connection, self.host, self.port
        )
        sockets = self._server.sockets or ()
        if self.port == 0 and sockets:
            self.port = int(sockets[0].getsockname()[1])
        self._ready.set()
        await self._stop_event.wait()
        self._server.close()
        await self._server.wait_closed()

    async def _check_upstream(
        self,
        target_host: str,
        target_port: int,
        timeout: float,  # noqa: ASYNC109 - thread-safe wrapper passes the budget
    ) -> bool:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", self.port), timeout=timeout
        )
        try:
            writer.write(
                f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n\r\n".encode()
            )
            await writer.drain()
            response = await asyncio.wait_for(reader.read(4096), timeout=timeout)
            return b" 200" in response[:64]
        finally:
            with contextlib.suppress(OSError):
                writer.close()

    # ------------------------------------------------------------------
    # Connection dispatch
    # ------------------------------------------------------------------

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            first_byte = await asyncio.wait_for(
                reader.readexactly(1), timeout=_HANDSHAKE_TIMEOUT
            )
            if first_byte == b"\x05":
                await self._handle_socks5_client(reader, writer)
            else:
                await self._handle_http_client(reader, writer, first_byte)
        except TimeoutError:
            logger.debug("Proxy: client handshake timeout")
        except asyncio.IncompleteReadError:
            logger.debug("Proxy: client closed during handshake")
        except (ConnectionError, OSError, ProxyError) as exc:
            logger.debug(f"Proxy: connection error: {exc}")
        finally:
            with contextlib.suppress(OSError):
                writer.close()
                await writer.wait_closed()

    # ------------------------------------------------------------------
    # HTTP client side
    # ------------------------------------------------------------------

    async def _handle_http_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, initial: bytes
    ) -> None:
        head = await self._read_headers(reader, initial)
        if not head:
            return
        if http_is_connect(head):
            first_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            parsed = http_parse_connect_first_line(first_line)
            if parsed is None:
                logger.debug("Proxy: malformed CONNECT request")
                return
            host, port = parsed
        else:
            parsed = http_extract_host_port(head)
            if parsed is None:
                logger.debug("Proxy: malformed HTTP request")
                return
            host, port = parsed

        upstream_reader, upstream_writer = await self._connect_upstream(host, port)
        try:
            if http_is_connect(head):
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            else:
                upstream_writer.write(http_rewrite_to_path_only(head))
                await upstream_writer.drain()
            await asyncio.gather(
                self._pipe(reader, upstream_writer),
                self._pipe(upstream_reader, writer),
            )
        finally:
            with contextlib.suppress(OSError):
                upstream_writer.close()
                await upstream_writer.wait_closed()

    async def _read_headers(
        self, reader: asyncio.StreamReader, initial: bytes = b""
    ) -> bytes:
        buffer = bytearray(initial)
        deadline = asyncio.get_running_loop().time() + _HANDSHAKE_TIMEOUT
        while b"\r\n\r\n" not in buffer:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return b""
            try:
                chunk = await asyncio.wait_for(reader.read(4096), timeout=remaining)
            except TimeoutError:
                return b""
            if not chunk:
                break
            buffer.extend(chunk)
            if len(buffer) > _HEADER_LIMIT:
                break
        return bytes(buffer)

    # ------------------------------------------------------------------
    # SOCKS5 client side
    # ------------------------------------------------------------------

    async def _handle_socks5_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        greeting = await asyncio.wait_for(
            reader.readexactly(2), timeout=_HANDSHAKE_TIMEOUT
        )
        method_count = greeting[1]
        if method_count:
            await asyncio.wait_for(
                reader.readexactly(method_count), timeout=_HANDSHAKE_TIMEOUT
            )
        writer.write(socks5_method_selection(METHOD_NO_AUTH))
        await writer.drain()

        request = await asyncio.wait_for(
            reader.readexactly(4), timeout=_HANDSHAKE_TIMEOUT
        )
        _version, command, _reserved, address_type = socks5_parse_client_request(
            request
        )
        if command != CMD_CONNECT:
            writer.write(socks5_connect_failure())
            await writer.drain()
            return
        host, port = await self._read_socks5_address(reader, address_type)
        if host is None:
            writer.write(socks5_connect_failure())
            await writer.drain()
            return

        upstream_reader, upstream_writer = await self._connect_upstream(host, port)
        try:
            writer.write(
                socks5_connect_response(
                    ATYP_IPV4,
                    socket.inet_aton("0.0.0.0"),  # noqa: S104 - bind-address placeholder
                    0,
                )
            )
            await writer.drain()
            await asyncio.gather(
                self._pipe(reader, upstream_writer),
                self._pipe(upstream_reader, writer),
            )
        finally:
            with contextlib.suppress(OSError):
                upstream_writer.close()
                await upstream_writer.wait_closed()

    async def _read_socks5_address(
        self, reader: asyncio.StreamReader, address_type: int
    ) -> tuple[str | None, int]:
        try:
            if address_type == ATYP_IPV4:
                raw = await asyncio.wait_for(
                    reader.readexactly(4), timeout=_HANDSHAKE_TIMEOUT
                )
                host = socket.inet_ntoa(raw)
            elif address_type == ATYP_DOMAIN:
                length = (
                    await asyncio.wait_for(
                        reader.readexactly(1), timeout=_HANDSHAKE_TIMEOUT
                    )
                )[0]
                host = (
                    await asyncio.wait_for(
                        reader.readexactly(length), timeout=_HANDSHAKE_TIMEOUT
                    )
                ).decode()
            elif address_type == ATYP_IPV6:
                raw = await asyncio.wait_for(
                    reader.readexactly(16), timeout=_HANDSHAKE_TIMEOUT
                )
                host = socket.inet_ntop(socket.AF_INET6, raw)
            else:
                return None, 0
            raw_port = await asyncio.wait_for(
                reader.readexactly(2), timeout=_HANDSHAKE_TIMEOUT
            )
            return host, struct.unpack("!H", raw_port)[0]
        except (TimeoutError, asyncio.IncompleteReadError):
            return None, 0

    # ------------------------------------------------------------------
    # Upstream
    # ------------------------------------------------------------------

    async def _connect_upstream(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if not self.has_upstream:
            return await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=_CONNECT_TIMEOUT
            )
        if self.upstream_protocol == ProxyProtocol.SOCKS5:
            return await self._connect_socks5_upstream(host, port)
        return await self._connect_http_upstream(host, port)

    async def _connect_http_upstream(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        auth_b64 = basic_auth_b64(self.username, self.password)
        for attempt in range(_MAX_429_RETRIES + 1):
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.upstream_host, self.upstream_port),
                    timeout=_CONNECT_TIMEOUT,
                )
            except TimeoutError:
                raise ProxyError("upstream connect timeout") from None
            try:
                writer.write(http_build_connect(host, port, auth_b64).encode())
                await writer.drain()
                response = await self._read_headers(reader)
            except (ConnectionError, OSError):
                with contextlib.suppress(OSError):
                    writer.close()
                raise
            if b" 200" in response[:64]:
                return reader, writer
            with contextlib.suppress(OSError):
                writer.close()
                await writer.wait_closed()
            if b" 429" in response[:64] and attempt < _MAX_429_RETRIES:
                # The upstream proxy rate-limited the CONNECT; jitter the retry.
                delay = (2**attempt) * (0.5 + random.random())  # noqa: S311
                logger.debug(
                    f"Proxy: upstream CONNECT 429 for {host}:{port}, retry in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
                continue
            raise ProxyError(f"upstream CONNECT failed: {response[:100]!r}")
        raise ProxyError("upstream CONNECT failed after retries")

    async def _connect_socks5_upstream(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.upstream_host, self.upstream_port),
            timeout=_CONNECT_TIMEOUT,
        )
        methods = [METHOD_NO_AUTH]
        if self.username:
            methods.append(METHOD_USER_PASS)
        writer.write(socks5_greeting(methods))
        await writer.drain()

        selection = await reader.readexactly(2)
        method = socks5_parse_method(selection)
        if method == METHOD_USER_PASS:
            if not self.username:
                writer.close()
                raise ProxyError("upstream SOCKS5 requires auth")
            writer.write(socks5_auth(self.username, self.password))
            await writer.drain()
            if not socks5_parse_auth(await reader.readexactly(2)):
                writer.close()
                raise ProxyError("upstream SOCKS5 auth failed")
        elif method != METHOD_NO_AUTH:
            writer.close()
            raise ProxyError(f"upstream SOCKS5 method {method} not supported")

        if self._is_ipv4(host):
            writer.write(socks5_connect_request_ipv4(socket.inet_aton(host), port))
        elif self._is_ipv6(host):
            writer.write(
                socks5_connect_request_ipv6(
                    socket.inet_pton(socket.AF_INET6, host), port
                )
            )
        else:
            writer.write(socks5_connect_request(host, port))
        await writer.drain()

        header = await reader.readexactly(4)
        reply, address_type = socks5_parse_connect(header)
        if reply != REP_SUCCESS:
            writer.close()
            raise ProxyError(f"upstream SOCKS5 CONNECT failed, rep={reply}")
        if address_type == ATYP_IPV4:
            await reader.readexactly(6)
        elif address_type == ATYP_DOMAIN:
            domain_length = (await reader.readexactly(1))[0]
            await reader.readexactly(domain_length + 2)
        elif address_type == ATYP_IPV6:
            await reader.readexactly(18)
        return reader, writer

    @staticmethod
    def _is_ipv4(host: str) -> bool:
        try:
            socket.inet_pton(socket.AF_INET, host)
        except OSError:
            return False
        return True

    @staticmethod
    def _is_ipv6(host: str) -> bool:
        try:
            socket.inet_pton(socket.AF_INET6, host)
        except OSError:
            return False
        return True

    # ------------------------------------------------------------------
    # Pipe
    # ------------------------------------------------------------------

    async def _pipe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except (ConnectionError, OSError, asyncio.IncompleteReadError) as exc:
            logger.debug(f"Proxy: pipe closed: {exc}")
        finally:
            with contextlib.suppress(OSError):
                writer.close()


__all__ = ["AsyncTransport", "ProxyError", "socks5_decode_addr"]
