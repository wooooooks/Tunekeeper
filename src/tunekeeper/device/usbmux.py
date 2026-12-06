"""usbmux: PC에서 USB 기기의 포트로 TCP 터널을 열어 주는 Apple 서비스와의 통신."""
from __future__ import annotations

import plistlib
import socket
import struct
from dataclasses import dataclass

from tunekeeper.device.transport import Stream, recv_exact, send_all
from tunekeeper.domain.errors import DeviceDisconnectedError, DeviceProtocolError

_HEADER = struct.Struct("<IIII")  # 전체 길이, 버전(1=plist), 메시지 종류(8=plist), 태그
_VERSION_PLIST, _TYPE_PLIST = 1, 8


@dataclass(frozen=True)
class UsbDevice:
    device_id: int
    udid: str


class UsbmuxClient:
    """요청 하나마다 응답 하나. connect() 후에는 이 연결이 터널로 바뀌므로 더 쓸 수 없다."""

    def __init__(self, stream: Stream):
        self._stream = stream
        self._tag = 0

    def request(self, message: dict) -> dict:
        payload = plistlib.dumps({"ClientVersionString": "TuneKeeper", "ProgName": "TuneKeeper", **message})
        self._tag += 1
        send_all(self._stream, _HEADER.pack(_HEADER.size + len(payload), _VERSION_PLIST, _TYPE_PLIST, self._tag)
                 + payload)
        length, *_ = _HEADER.unpack(recv_exact(self._stream, _HEADER.size))
        try:
            return plistlib.loads(recv_exact(self._stream, length - _HEADER.size))
        except plistlib.InvalidFileException as e:
            raise DeviceProtocolError(f"usbmux 응답 해석 실패: {e}") from e

    def list_usb_devices(self) -> list[UsbDevice]:
        res = self.request({"MessageType": "ListDevices"})
        return [UsbDevice(d["DeviceID"], d["Properties"]["SerialNumber"])
                for d in res.get("DeviceList", [])
                if d.get("Properties", {}).get("ConnectionType") == "USB"]

    def read_pair_record(self, udid: str) -> dict | None:
        res = self.request({"MessageType": "ReadPairRecord", "PairRecordID": udid})
        data = res.get("PairRecordData")
        return plistlib.loads(data) if data else None

    def read_buid(self) -> str | None:
        return self.request({"MessageType": "ReadBUID"}).get("BUID")

    def connect(self, device_id: int, port: int) -> Stream:
        res = self.request({"MessageType": "Connect", "DeviceID": device_id,
                            "PortNumber": socket.htons(port)})
        if res.get("Number", -1) != 0:
            raise DeviceDisconnectedError(f"기기 포트 {port} 연결 거부 (코드 {res.get('Number')})")
        return self._stream

    def close(self) -> None:
        try:
            self._stream.close()
        except OSError:
            pass
