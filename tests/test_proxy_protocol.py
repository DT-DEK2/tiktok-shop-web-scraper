from src.utils.proxy.protocol import (
    ATYP_IPV4,
    METHOD_NO_AUTH,
    basic_auth_b64,
    http_build_connect,
    http_extract_host_port,
    http_is_connect,
    http_parse_connect_first_line,
    http_rewrite_to_path_only,
    socks5_auth,
    socks5_greeting,
    socks5_method_selection,
    socks5_parse_auth,
    socks5_parse_connect,
    socks5_parse_method,
)


def test_http_build_connect_with_auth() -> None:
    request = http_build_connect("shop.tiktok.com", 443, basic_auth_b64("u", "p"))
    assert request.startswith("CONNECT shop.tiktok.com:443 HTTP/1.1\r\n")
    assert "Proxy-Authorization: Basic dTpw\r\n" in request
    assert request.endswith("\r\n\r\n")


def test_http_is_connect() -> None:
    assert http_is_connect(b"CONNECT host:443 HTTP/1.1\r\n\r\n")
    assert not http_is_connect(b"GET http://host/ HTTP/1.1\r\n\r\n")


def test_http_parse_connect_first_line() -> None:
    assert http_parse_connect_first_line("CONNECT host:443 HTTP/1.1") == ("host", 443)
    assert http_parse_connect_first_line("nonsense") is None


def test_http_extract_host_port_absolute_url() -> None:
    request = b"GET http://example.com/a?b=1 HTTP/1.1\r\nHost: example.com\r\n\r\n"
    assert http_extract_host_port(request) == ("example.com", 80)


def test_http_extract_host_port_from_header() -> None:
    request = b"GET /a HTTP/1.1\r\nHost: example.com:8080\r\n\r\n"
    assert http_extract_host_port(request) == ("example.com", 8080)


def test_http_rewrite_to_path_only() -> None:
    request = (
        b"GET http://example.com/a?b=1 HTTP/1.1\r\nProxy-Connection: keep-alive\r\n\r\n"
    )
    rewritten = http_rewrite_to_path_only(request)
    assert rewritten.startswith(b"GET /a?b=1 HTTP/1.1\r\n")
    assert b"Proxy-Connection" not in rewritten
    assert rewritten.endswith(b"\r\n\r\n")


def test_http_rewrite_preserves_body_after_headers() -> None:
    request = b"POST http://example.com/a HTTP/1.1\r\nHost: example.com\r\n\r\nBODYDATA"
    rewritten = http_rewrite_to_path_only(request)
    assert rewritten == b"POST /a HTTP/1.1\r\nHost: example.com\r\n\r\nBODYDATA"


def test_socks5_method_selection_and_parsing() -> None:
    assert socks5_method_selection(0) == b"\x05\x00"
    assert socks5_parse_method(b"\x05\x00") == METHOD_NO_AUTH
    assert socks5_parse_method(b"\x05") == -1


def test_socks5_auth_roundtrip() -> None:
    payload = socks5_auth("user", "pass")
    assert payload[0] == 0x01
    assert payload[1] == 4
    assert payload[2:6] == b"user"
    assert socks5_parse_auth(b"\x01\x00")
    assert not socks5_parse_auth(b"\x01\x01")


def test_socks5_greeting() -> None:
    assert socks5_greeting([0x00, 0x02]) == b"\x05\x02\x00\x02"


def test_socks5_parse_connect() -> None:
    assert socks5_parse_connect(b"\x05\x00\x00" + bytes([ATYP_IPV4])) == (0, ATYP_IPV4)


def test_basic_auth_b64_requires_both() -> None:
    assert basic_auth_b64("", "") is None
    assert basic_auth_b64("u", "") is None
    assert basic_auth_b64("u", "p") == "dTpw"
