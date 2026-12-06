"""AFC(Apple File Conduit) 클라이언트 — 읽기 전용.

쓰기/삭제/이름 변경 명령은 일부러 구현하지 않는다. 파일은 항상 읽기 모드로만 연다.
"""
from __future__ import annotations

import io
import struct
from typing import BinaryIO, Callable

from tunekeeper.device.transport import Stream, recv_exact, send_all
from tunekeeper.domain.errors import DeviceProtocolError

MAGIC = b"CFA6LPAA"
_HEADER = struct.Struct("<8sQQQQ")  # magic, 전체 길이, 헤더+파라미터 길이, 패킷 번호, 명령

OP_STATUS = 1
OP_DATA = 2
OP_READ_DIR = 3
OP_GET_FILE_INFO = 10
OP_FILE_OPEN = 13
OP_FILE_OPEN_RES = 14
OP_FILE_READ = 15
OP_FILE_CLOSE = 20

MODE_READ_ONLY = 1
CHUNK_SIZE = 1 << 20

STATUS_OBJECT_NOT_FOUND = 8


class AfcError(DeviceProtocolError):
    def __init__(self, code: int, op: int, path: str = ""):
        self.code = code
        super().__init__(f"AFC 오류 코드 {code} (명령 {op}{', ' + path if path else ''})")


class AfcClient:
    def __init__(self, stream: Stream):
        self._stream = stream
        self._packet = 0

    def _call(self, op: int, params: bytes = b"", path: str = "") -> tuple[int, bytes]:
        length = _HEADER.size + len(params)
        send_all(self._stream, _HEADER.pack(MAGIC, length, length, self._packet, op) + params)
        self._packet += 1
        magic, entire, _this, _num, rop = _HEADER.unpack(recv_exact(self._stream, _HEADER.size))
        if magic != MAGIC:
            raise DeviceProtocolError("AFC 응답 형식 오류")
        body = recv_exact(self._stream, entire - _HEADER.size)
        if rop == OP_STATUS:
            code = struct.unpack_from("<Q", body)[0]
            if code != 0:
                raise AfcError(code, op, path)
        return rop, body

    def listdir(self, path: str) -> list[str]:
        _, body = self._call(OP_READ_DIR, path.encode() + b"\0", path)
        return [n for n in body.decode("utf-8", "replace").split("\0") if n not in ("", ".", "..")]

    def stat(self, path: str) -> dict[str, str]:
        _, body = self._call(OP_GET_FILE_INFO, path.encode() + b"\0", path)
        fields = body.decode("utf-8", "replace").split("\0")
        return dict(zip(fields[0::2], fields[1::2]))

    def exists(self, path: str) -> bool:
        try:
            self.stat(path)
            return True
        except AfcError as e:
            if e.code == STATUS_OBJECT_NOT_FOUND:
                return False
            raise

    def _open(self, path: str) -> int:
        rop, body = self._call(OP_FILE_OPEN, struct.pack("<Q", MODE_READ_ONLY) + path.encode() + b"\0", path)
        if rop != OP_FILE_OPEN_RES:
            raise DeviceProtocolError(f"파일 열기 응답 이상 (명령 {rop}): {path}")
        return struct.unpack_from("<Q", body)[0]

    def _close(self, handle: int) -> None:
        self._call(OP_FILE_CLOSE, struct.pack("<Q", handle))

    def copy_to(self, path: str, out: BinaryIO, limit: int | None = None,
                on_progress: Callable[[int], None] | None = None) -> int:
        """기기 파일을 조각 단위로 out 에 쓴다. 쓴 바이트 수를 돌려준다."""
        handle = self._open(path)
        written = 0
        try:
            while limit is None or written < limit:
                want = CHUNK_SIZE if limit is None else min(CHUNK_SIZE, limit - written)
                _, chunk = self._call(OP_FILE_READ, struct.pack("<QQ", handle, want), path)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)
                if on_progress:
                    on_progress(len(chunk))
        finally:
            self._close(handle)
        return written

    def read_head(self, path: str, size: int) -> bytes:
        buf = io.BytesIO()
        self.copy_to(path, buf, limit=size)
        return buf.getvalue()

    def close(self) -> None:
        try:
            self._stream.close()
        except OSError:
            pass
