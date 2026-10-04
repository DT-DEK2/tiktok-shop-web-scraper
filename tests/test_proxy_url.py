import pytest

from src.utils.proxy.url import parse_proxy_url


def test_empty_value_is_direct_connection() -> None:
    assert parse_proxy_url("") is None
    assert parse_proxy_url("   ") is None


def test_ip_port() -> None:
    config = parse_proxy_url("1.2.3.4:8080")
    assert config is not None
    assert (config.host, config.port, config.username, config.password) == (
        "1.2.3.4",
        8080,
        "",
        "",
    )
    assert config.protocol == "http"


def test_ip_port_user_pass() -> None:
    config = parse_proxy_url("1.2.3.4:8080:alice:secret")
    assert config is not None
    assert (config.host, config.port, config.username, config.password) == (
        "1.2.3.4",
        8080,
        "alice",
        "secret",
    )


def test_url_form() -> None:
    config = parse_proxy_url("http://alice:secret@1.2.3.4:8080")
    assert config is not None
    assert (config.host, config.port, config.username, config.password) == (
        "1.2.3.4",
        8080,
        "alice",
        "secret",
    )
    assert config.protocol == "http"


def test_socks5_form() -> None:
    config = parse_proxy_url("socks5://alice:secret@1.2.3.4:1080")
    assert config is not None
    assert config.protocol == "socks5"
    assert config.port == 1080


def test_password_with_colon() -> None:
    config = parse_proxy_url("http://alice:se:cret@1.2.3.4:8080")
    assert config is not None
    assert config.password == "se:cret"  # noqa: S105 - test fixture, not a secret


def test_invalid_protocol() -> None:
    with pytest.raises(ValueError, match="Unsupported proxy protocol"):
        parse_proxy_url("ftp://1.2.3.4:21")


def test_invalid_shape() -> None:
    with pytest.raises(ValueError, match="Invalid proxy string"):
        parse_proxy_url("1.2.3.4")


def test_invalid_port() -> None:
    with pytest.raises(ValueError, match="Invalid proxy port"):
        parse_proxy_url("1.2.3.4:not-a-port")
