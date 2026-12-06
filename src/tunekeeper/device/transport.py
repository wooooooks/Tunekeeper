"""소켓 공통 처리. 테스트에서는 connect 함수를 가짜로 바꿔 끼운다."""
from __future__ import annotations

import socket
from typing import Callable, Protocol

from tunekeeper.domain.errors import DeviceDisconnectedError

USBMUX_ADDR = ("127.0.0.1", 27015)


class Stream(Protocol):
    def sendall(self, data: bytes) -> None: ...
    def recv(self, n: int) -> bytes: ...
    def close(self) -> None: ...


Connector = Callable[[], Stream]


def tcp_usbmux_connector(timeout: float = 30.0) -> Stream:
    return socket.create_connection(USBMUX_ADDR, timeout=timeout)


def recv_exact(stream: Stream, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = stream.recv(n - len(buf))
        except OSError as e:
            raise DeviceDisconnectedError(str(e)) from e
        if not chunk:
            raise DeviceDisconnectedError("응답 도중 연결 종료")
        buf += chunk
    return bytes(buf)


def send_all(stream: Stream, data: bytes) -> None:
    try:
        stream.sendall(data)
    except OSError as e:
        raise DeviceDisconnectedError(str(e)) from e
