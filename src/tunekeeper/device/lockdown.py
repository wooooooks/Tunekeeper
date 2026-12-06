"""lockdownd: 기기 정보 조회와 서비스(AFC 등) 시작을 담당하는 기기 쪽 데몬."""
from __future__ import annotations

import plistlib
import ssl
import struct
import tempfile
from pathlib import Path

from tunekeeper.device.transport import Stream, recv_exact, send_all
from tunekeeper.domain.errors import (DeviceLockedError, DeviceNotTrustedError,
                                     DeviceProtocolError)

LOCKDOWN_PORT = 62078
_LEN = struct.Struct(">I")
_NOT_TRUSTED = {"InvalidHostID", "SessionInactive", "PairingDialogResponsePending", "UserDeniedPairing"}
_LOCKED = {"PasswordProtected"}


def _raise_for_error(res: dict) -> dict:
    err = res.get("Error")
    if err is None:
        return res
    if err in _LOCKED:
        raise DeviceLockedError()
    if err in _NOT_TRUSTED:
        raise DeviceNotTrustedError()
    raise DeviceProtocolError(f"lockdown 오류: {err} (요청 {res.get('Request')})")


class LockdownClient:
    def __init__(self, stream: Stream):
        self._stream = stream

    def request(self, message: dict) -> dict:
        payload = plistlib.dumps({"Label": "TuneKeeper", **message})
        send_all(self._stream, _LEN.pack(len(payload)) + payload)
        (length,) = _LEN.unpack(recv_exact(self._stream, _LEN.size))
        return _raise_for_error(plistlib.loads(recv_exact(self._stream, length)))

    def query_type(self) -> str:
        return self.request({"Request": "QueryType"}).get("Type", "")

    def start_session(self, pair_record: dict, system_buid: str) -> None:
        res = self.request({"Request": "StartSession", "HostID": pair_record["HostID"],
                            "SystemBUID": system_buid})
        if res.get("EnableSessionSSL"):
            self._stream = _wrap_tls(self._stream, pair_record)

    def get_value(self, key: str):
        return self.request({"Request": "GetValue", "Key": key}).get("Value")

    def start_service(self, name: str) -> int:
        res = self.request({"Request": "StartService", "Service": name})
        if res.get("EnableServiceSSL"):
            raise DeviceProtocolError(f"{name} 서비스가 SSL을 요구합니다 (지원 안 함)")
        return int(res["Port"])

    def close(self) -> None:
        try:
            self._stream.close()
        except OSError:
            pass


def _wrap_tls(stream, pair_record: dict):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE          # 기기 인증서는 자체 서명이라 검증 대상이 아니다
    ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    ctx.set_ciphers("ALL:@SECLEVEL=0")       # 구형 iOS 인증서(SHA1) 호환
    # load_cert_chain 은 파일 경로만 받는다 → 임시 폴더에 쓰고 블록이 끝나면 바로 지운다
    with tempfile.TemporaryDirectory() as td:
        cert, key = Path(td, "host.pem"), Path(td, "key.pem")
        cert.write_bytes(pair_record["HostCertificate"])
        key.write_bytes(pair_record["HostPrivateKey"])
        ctx.load_cert_chain(cert, key)
    return ctx.wrap_socket(stream)
