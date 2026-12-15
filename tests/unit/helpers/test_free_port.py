import socket
from typing import Any

import pytest


def free_port() -> Any:
    """
    Return an unused local TCP port StrictDoc's --port will accept.

    StrictDoc allows [1024, 65000]. Binding to port 0 lets the OS pick an
    ephemeral port, and on Windows those can be above 65000, which then fails
    argparse before the server starts.
    """
    for _ in range(100):
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        finally:
            sock.close()
        if 1024 <= port <= 65000:
            return port
    msg = (
        "could not find a free TCP port in StrictDoc's allowed range "
        "[1024, 65000]"
    )
    raise RuntimeError(msg)


def test_free_port_stays_inside_strictdoc_cli_range() -> None:
    for _ in range(20):
        port = free_port()
        assert 1024 <= port <= 65000


def test_free_port_retries_when_os_gives_port_above_65000(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports = iter([65001, 65535, 4242])

    class FakeSocket:
        def bind(self, _addr: Any) -> None:
            return None

        def getsockname(self) -> Any:
            return ("127.0.0.1", next(ports))

        def close(self) -> None:
            return None

    monkeypatch.setattr(socket, "socket", lambda *_a, **_k: FakeSocket())
    assert free_port() == 4242
