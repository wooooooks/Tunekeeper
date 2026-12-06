"""기기 연결 전체 과정을 묶은 세션: usbmux → 페어링 기록 → lockdown(TLS) → AFC."""
from __future__ import annotations

from tunekeeper.device.afc import AfcClient
from tunekeeper.device.lockdown import LOCKDOWN_PORT, LockdownClient
from tunekeeper.device.transport import Connector, tcp_usbmux_connector
from tunekeeper.device.usbmux import UsbDevice, UsbmuxClient
from tunekeeper.domain.errors import (DeviceNotFoundError, DeviceNotTrustedError,
                                     DeviceServiceUnavailableError)
from tunekeeper.domain.models import DeviceInfo

AFC_SERVICE = "com.apple.afc"


def _open_mux(connector: Connector) -> UsbmuxClient:
    try:
        return UsbmuxClient(connector())
    except OSError as e:
        raise DeviceServiceUnavailableError(str(e)) from e


def list_devices(connector: Connector = tcp_usbmux_connector) -> list[UsbDevice]:
    mux = _open_mux(connector)
    try:
        return mux.list_usb_devices()
    finally:
        mux.close()


class DeviceSession:
    """with 문으로 쓴다. 열려 있는 동안 info 와 afc 를 사용할 수 있다."""

    def __init__(self, udid: str | None = None, connector: Connector = tcp_usbmux_connector):
        self._udid = udid
        self._connector = connector
        self._lockdown: LockdownClient | None = None
        self.afc: AfcClient | None = None
        self.info: DeviceInfo | None = None

    def __enter__(self) -> "DeviceSession":
        try:
            self.open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def open(self) -> None:
        control = _open_mux(self._connector)
        try:
            devices = control.list_usb_devices()
            device = next((d for d in devices if self._udid in (None, d.udid)), None)
            if device is None:
                raise DeviceNotFoundError()
            pair = control.read_pair_record(device.udid)
            if not pair:
                raise DeviceNotTrustedError()
            buid = pair.get("SystemBUID") or control.read_buid()
        finally:
            control.close()

        self._lockdown = LockdownClient(_open_mux(self._connector).connect(device.device_id, LOCKDOWN_PORT))
        self._lockdown.start_session(pair, buid)
        self.info = DeviceInfo(
            udid=device.udid,
            name=self._lockdown.get_value("DeviceName") or "",
            product_type=self._lockdown.get_value("ProductType") or "",
            ios_version=self._lockdown.get_value("ProductVersion") or "",
        )
        port = self._lockdown.start_service(AFC_SERVICE)
        self.afc = AfcClient(_open_mux(self._connector).connect(device.device_id, port))

    def close(self) -> None:
        if self.afc:
            self.afc.close()
            self.afc = None
        if self._lockdown:
            self._lockdown.close()
            self._lockdown = None
