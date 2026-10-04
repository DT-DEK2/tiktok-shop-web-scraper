import socket


def find_free_port(host: str = "127.0.0.1") -> int:
    """Return a currently free TCP port on ``host`` (bind-and-release probe)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
