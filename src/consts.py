from enum import StrEnum


class Environment(StrEnum):
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class ProxyProtocol(StrEnum):
    """Upstream proxy protocol understood by the local proxy middleware."""

    HTTP = "http"
    SOCKS5 = "socks5"
