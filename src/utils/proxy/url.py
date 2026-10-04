"""Parse upstream proxy strings into a typed configuration."""

from dataclasses import dataclass

from src.consts import ProxyProtocol


_VALID_PROTOCOLS = {ProxyProtocol.HTTP.value, ProxyProtocol.SOCKS5.value}
_IP_PORT_PARTS = 2
_IP_PORT_CRED_PARTS = 4


@dataclass(frozen=True)
class ProxyConfig:
    """Upstream proxy endpoint and credentials."""

    host: str
    port: int
    username: str = ""
    password: str = ""
    protocol: str = ProxyProtocol.HTTP.value


def parse_proxy_url(
    raw: str, *, protocol: str = ProxyProtocol.HTTP.value
) -> ProxyConfig | None:
    """Parse a proxy string, returning ``None`` for an empty value.

    Accepted forms:
        ip:port
        ip:port:user:pass
        http://user:pass@ip:port
        socks5://user:pass@ip:port
    """
    value = raw.strip()
    if not value:
        return None

    scheme = protocol
    remainder = value
    if "://" in value:
        scheme, remainder = value.split("://", 1)
    scheme = scheme.lower()
    if scheme not in _VALID_PROTOCOLS:
        raise ValueError(f"Unsupported proxy protocol: {scheme}")

    username = ""
    password = ""
    if "@" in remainder:
        credentials, host_port = remainder.rsplit("@", 1)
        if ":" in credentials:
            username, password = credentials.split(":", 1)
        else:
            username = credentials
        host, port_text = _split_host_port(host_port)
    else:
        parts = remainder.split(":")
        if len(parts) == _IP_PORT_PARTS:
            host, port_text = parts
        elif len(parts) == _IP_PORT_CRED_PARTS:
            host, port_text, username, password = parts
        else:
            raise ValueError(f"Invalid proxy string: {raw!r}")

    try:
        port = int(port_text)
    except ValueError:
        raise ValueError(f"Invalid proxy port: {port_text!r}") from None
    return ProxyConfig(
        host=host,
        port=port,
        username=username,
        password=password,
        protocol=scheme,
    )


def _split_host_port(value: str) -> tuple[str, str]:
    if ":" not in value:
        raise ValueError(f"Missing proxy port in: {value!r}")
    return tuple(value.rsplit(":", 1))  # type: ignore[return-value]
