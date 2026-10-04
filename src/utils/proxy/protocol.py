"""SOCKS5 and HTTP CONNECT wire helpers for the local proxy middleware."""

import base64
import re
import socket
import struct


# ======================================================================
# SOCKS5 constants
# ======================================================================

SOCKS5_VER = 0x05
CMD_CONNECT = 0x01
ATYP_IPV4 = 0x01
ATYP_DOMAIN = 0x03
ATYP_IPV6 = 0x04
REP_SUCCESS = 0x00
REP_GENERAL_FAILURE = 0x01
REP_CONNECTION_NOT_ALLOWED = 0x02
REP_NETWORK_UNREACHABLE = 0x03
REP_HOST_UNREACHABLE = 0x04
REP_CONNECTION_REFUSED = 0x05
REP_TTL_EXPIRED = 0x06
REP_COMMAND_NOT_SUPPORTED = 0x07
REP_ADDRESS_TYPE_NOT_SUPPORTED = 0x08
METHOD_NO_AUTH = 0x00
METHOD_USER_PASS = 0x02


# ======================================================================
# SOCKS5 - builders
# ======================================================================


def socks5_greeting(methods: list[int]) -> bytes:
    """Build client greeting: version, nmethods, methods."""
    return bytes([SOCKS5_VER, len(methods)]) + bytes(methods)


def socks5_method_selection(method: int) -> bytes:
    """Build server method selection response."""
    return bytes([SOCKS5_VER, method])


def socks5_auth(username: str, password: str) -> bytes:
    """Build RFC 1929 username/password auth payload."""
    user = username.encode()
    secret = password.encode()
    return bytes([0x01, len(user)]) + user + bytes([len(secret)]) + secret


def socks5_auth_response(success: bool) -> bytes:
    """Build RFC 1929 auth response."""
    return bytes([0x01, 0x00 if success else 0x01])


def socks5_connect_request(host: str, port: int) -> bytes:
    """Build CONNECT request using domain name ATYP."""
    host_bytes = host.encode()
    return (
        bytes([SOCKS5_VER, CMD_CONNECT, 0x00, ATYP_DOMAIN])
        + bytes([len(host_bytes)])
        + host_bytes
        + struct.pack("!H", port)
    )


def socks5_connect_request_ipv4(addr_bytes: bytes, port: int) -> bytes:
    """Build CONNECT request for an IPv4 address."""
    return (
        bytes([SOCKS5_VER, CMD_CONNECT, 0x00, ATYP_IPV4])
        + addr_bytes
        + struct.pack("!H", port)
    )


def socks5_connect_request_ipv6(addr_bytes: bytes, port: int) -> bytes:
    """Build CONNECT request for an IPv6 address."""
    return (
        bytes([SOCKS5_VER, CMD_CONNECT, 0x00, ATYP_IPV6])
        + addr_bytes
        + struct.pack("!H", port)
    )


def socks5_connect_response(atyp: int, addr_bytes: bytes, port: int) -> bytes:
    """Build CONNECT success response with bind address."""
    return (
        bytes([SOCKS5_VER, REP_SUCCESS, 0x00, atyp])
        + addr_bytes
        + struct.pack("!H", port)
    )


def socks5_connect_failure(rep: int = REP_GENERAL_FAILURE) -> bytes:
    """Build CONNECT failure response with all-zero bind."""
    return (
        bytes([SOCKS5_VER, rep, 0x00, ATYP_IPV4])
        + b"\x00\x00\x00\x00"
        + struct.pack("!H", 0)
    )


# ======================================================================
# SOCKS5 - parsers
# ======================================================================


def socks5_parse_method(data: bytes) -> int:
    """Parse method selection response, return chosen method or -1."""
    if len(data) < 2:
        return -1
    return data[1]


def socks5_parse_auth(data: bytes) -> bool:
    """Parse auth response, return True if success."""
    return len(data) >= 2 and data[1] == 0x00


def socks5_parse_connect(data: bytes) -> tuple[int, int]:
    """Parse (rep_code, atyp) from CONNECT response header."""
    if len(data) < 4:
        return (-1, -1)
    return (data[1], data[3])


def socks5_parse_client_request(data: bytes) -> tuple[int, int, int, int]:
    """Parse (version, cmd, rsv, atyp) from the 4-byte client request header."""
    if len(data) < 4:
        return (-1, -1, -1, -1)
    return struct.unpack("!BBBB", data)


def socks5_decode_addr(atyp: int, addr_bytes: bytes) -> str:
    """Decode an address payload for IPv4, IPv6 or domain ATYP."""
    if atyp == ATYP_IPV4:
        return socket.inet_ntoa(addr_bytes)
    if atyp == ATYP_IPV6:
        return socket.inet_ntop(socket.AF_INET6, addr_bytes)
    return addr_bytes.decode()


# ======================================================================
# HTTP - helpers
# ======================================================================


def http_build_connect(host: str, port: int, auth_b64: str | None = None) -> str:
    """Build the HTTP CONNECT request sent to the upstream proxy."""
    request = f"CONNECT {host}:{port} HTTP/1.1\r\n"
    if auth_b64:
        request += f"Proxy-Authorization: Basic {auth_b64}\r\n"
    request += f"Host: {host}:{port}\r\n\r\n"
    return request


def http_rewrite_to_path_only(request: bytes) -> bytes:
    """Rewrite an absolute-form request line to path-only for a tunneled origin.

    Header termination is rebuilt as exactly one ``\\r\\n\\r\\n`` and any bytes
    following it (a body) are preserved.
    """
    terminator = b"\r\n\r\n"
    index = request.find(terminator)
    if index == -1:
        head, rest = request, b""
    else:
        head, rest = request[:index], request[index + len(terminator) :]
    lines = head.split(b"\r\n")
    if not lines:
        return request
    first = lines[0].decode("latin-1", errors="replace")
    parts = first.split(" ")
    if len(parts) >= 2 and parts[1].startswith("http://"):
        match = re.match(r"http://[^/:]+(?::\d+)?(/.*)?", parts[1])
        path = match.group(1) if match and match.group(1) else "/"
        lines[0] = f"{parts[0]} {path} HTTP/1.1".encode()
    output = [lines[0]]
    for line in lines[1:]:
        if line.lower().startswith(b"proxy-"):
            continue
        output.append(line)
    return b"\r\n".join(output) + terminator + rest


def http_parse_connect_first_line(first_line: str) -> tuple[str, int] | None:
    """Parse ``CONNECT host:port HTTP/1.1`` from the first line."""
    match = re.match(r"CONNECT\s+(.+):(\d+)\s+HTTP", first_line)
    if match:
        return match.group(1), int(match.group(2))
    return None


def http_extract_host_port(request: bytes) -> tuple[str, int] | None:
    """Extract target host:port from an absolute URL or a Host header."""
    first_line = request.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    parts = first_line.split(" ")
    if len(parts) >= 2:
        url = parts[1]
        match = re.match(r"http://([^/:]+)(?::(\d+))?(/.*)?", url)
        if match:
            host = match.group(1)
            port = int(match.group(2)) if match.group(2) else 80
            return host, port
    for line in request.split(b"\r\n"):
        if line.lower().startswith(b"host:"):
            host_header = line.split(b": ", 1)[1].decode("latin-1", errors="replace")
            if ":" in host_header:
                host, port_str = host_header.rsplit(":", 1)
                return host, int(port_str)
            return host_header, 80
    return None


def http_is_connect(request: bytes) -> bool:
    """Check whether an HTTP request uses the CONNECT method."""
    first_line = request.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
    return first_line.upper().startswith("CONNECT ")


def basic_auth_b64(username: str, password: str) -> str | None:
    """Encode upstream proxy credentials for ``Proxy-Authorization: Basic``."""
    if not username or not password:
        return None
    raw = f"{username}:{password}".encode()
    return base64.b64encode(raw).decode("ascii")
