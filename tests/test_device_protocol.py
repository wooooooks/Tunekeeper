import io
import plistlib
import struct
import unittest

from tunekeeper.device.afc import (OP_DATA, OP_FILE_OPEN_RES, OP_READ_DIR, OP_FILE_OPEN,
                                  OP_FILE_READ, OP_FILE_CLOSE, AfcClient, AfcError, MODE_READ_ONLY)
from tunekeeper.device.lockdown import LockdownClient
from tunekeeper.device.transport import recv_exact
from tunekeeper.device.usbmux import UsbmuxClient
from tunekeeper.domain.errors import (DeviceDisconnectedError, DeviceLockedError,
                                     DeviceNotTrustedError, DeviceProtocolError)
from tests.fakes import FakeStream, afc_reply, afc_status, lockdown_reply, mux_reply


def afc_sent_ops(sent: bytes) -> list[int]:
    ops, pos = [], 0
    while pos < len(sent):
        _magic, _entire, this, _num, op = struct.unpack_from("<8sQQQQ", sent, pos)
        ops.append(op)
        pos += this
    return ops


class TransportTest(unittest.TestCase):
    def test_recv_exact_joins_small_chunks(self):
        self.assertEqual(recv_exact(FakeStream(b"0123456789", recv_limit=3), 10), b"0123456789")

    def test_recv_exact_raises_when_closed_early(self):
        with self.assertRaises(DeviceDisconnectedError):
            recv_exact(FakeStream(b"abc"), 5)


class UsbmuxTest(unittest.TestCase):
    def test_list_devices_keeps_only_usb(self):
        stream = FakeStream(mux_reply({"DeviceList": [
            {"DeviceID": 3, "Properties": {"SerialNumber": "UDID-USB", "ConnectionType": "USB"}},
            {"DeviceID": 4, "Properties": {"SerialNumber": "UDID-WIFI", "ConnectionType": "Network"}},
        ]}))
        devices = UsbmuxClient(stream).list_usb_devices()
        self.assertEqual([(d.device_id, d.udid) for d in devices], [(3, "UDID-USB")])
        length, version, msg_type, tag = struct.unpack_from("<IIII", stream.sent)
        self.assertEqual((length, version, msg_type, tag), (len(stream.sent), 1, 8, 1))
        self.assertEqual(plistlib.loads(stream.sent[16:])["MessageType"], "ListDevices")

    def test_read_pair_record(self):
        record = {"HostID": "H", "SystemBUID": "B"}
        stream = FakeStream(mux_reply({"PairRecordData": plistlib.dumps(record)}))
        self.assertEqual(UsbmuxClient(stream).read_pair_record("U"), record)

    def test_missing_pair_record_is_none(self):
        self.assertIsNone(UsbmuxClient(FakeStream(mux_reply({"Number": 2}))).read_pair_record("U"))

    def test_connect_uses_network_byte_order_port(self):
        stream = FakeStream(mux_reply({"Number": 0}))
        self.assertIs(UsbmuxClient(stream).connect(7, 62078), stream)
        self.assertEqual(plistlib.loads(stream.sent[16:])["PortNumber"], 0x7EF2)  # htons(62078)

    def test_connect_refused(self):
        with self.assertRaises(DeviceDisconnectedError):
            UsbmuxClient(FakeStream(mux_reply({"Number": 3}))).connect(7, 1)


class LockdownTest(unittest.TestCase):
    def test_get_value(self):
        stream = FakeStream(lockdown_reply({"Value": "iPhone"}))
        self.assertEqual(LockdownClient(stream).get_value("DeviceName"), "iPhone")
        (length,) = struct.unpack_from(">I", stream.sent)
        self.assertEqual(plistlib.loads(stream.sent[4:4 + length])["Key"], "DeviceName")

    def test_error_mapping(self):
        cases = {"PasswordProtected": DeviceLockedError, "InvalidHostID": DeviceNotTrustedError,
                 "SomethingElse": DeviceProtocolError}
        for err, exc in cases.items():
            with self.subTest(err=err), self.assertRaises(exc):
                LockdownClient(FakeStream(lockdown_reply({"Error": err}))).get_value("X")

    def test_start_service_returns_port(self):
        stream = FakeStream(lockdown_reply({"Port": 50123, "Service": "com.apple.afc"}))
        self.assertEqual(LockdownClient(stream).start_service("com.apple.afc"), 50123)


class AfcTest(unittest.TestCase):
    def test_listdir_skips_dots(self):
        afc = AfcClient(FakeStream(afc_reply(OP_DATA, b".\0..\0F00\0F01\0")))
        self.assertEqual(afc.listdir("/iTunes_Control/Music"), ["F00", "F01"])

    def test_stat(self):
        afc = AfcClient(FakeStream(afc_reply(OP_DATA, b"st_size\x00123\x00st_ifmt\x00S_IFREG\x00")))
        self.assertEqual(afc.stat("/a"), {"st_size": "123", "st_ifmt": "S_IFREG"})

    def test_error_status_raises(self):
        with self.assertRaises(AfcError) as ctx:
            AfcClient(FakeStream(afc_status(8))).listdir("/nope")
        self.assertEqual(ctx.exception.code, 8)

    def test_exists(self):
        self.assertFalse(AfcClient(FakeStream(afc_status(8))).exists("/nope"))
        self.assertTrue(AfcClient(FakeStream(afc_reply(OP_DATA, b"st_size\x001\x00"))).exists("/a"))
        with self.assertRaises(AfcError):
            AfcClient(FakeStream(afc_status(4))).exists("/denied")

    def test_copy_to_reads_until_empty_and_closes(self):
        stream = FakeStream(
            afc_reply(OP_FILE_OPEN_RES, struct.pack("<Q", 9)),
            afc_reply(OP_DATA, b"hello "), afc_reply(OP_DATA, b"world"), afc_reply(OP_DATA, b""),
            afc_status(0),
        )
        out, progress = io.BytesIO(), []
        n = AfcClient(stream).copy_to("/f.mp3", out, on_progress=progress.append)
        self.assertEqual((n, out.getvalue(), progress), (11, b"hello world", [6, 5]))
        self.assertEqual(afc_sent_ops(stream.sent),
                         [OP_FILE_OPEN, OP_FILE_READ, OP_FILE_READ, OP_FILE_READ, OP_FILE_CLOSE])

    def test_open_is_always_read_only(self):
        stream = FakeStream(afc_reply(OP_FILE_OPEN_RES, struct.pack("<Q", 1)),
                            afc_reply(OP_DATA, b"ab"), afc_status(0))
        AfcClient(stream).read_head("/f.mp3", 2)
        mode = struct.unpack_from("<Q", stream.sent, 40)[0]
        self.assertEqual(mode, MODE_READ_ONLY)

    def test_close_is_sent_even_when_read_fails(self):
        stream = FakeStream(afc_reply(OP_FILE_OPEN_RES, struct.pack("<Q", 1)), afc_status(7), afc_status(0))
        with self.assertRaises(AfcError):
            AfcClient(stream).copy_to("/f.mp3", io.BytesIO())
        self.assertEqual(afc_sent_ops(stream.sent)[-1], OP_FILE_CLOSE)

    def test_no_write_operations_exist(self):
        """읽기 전용 보장: 쓰기/삭제 계열 메서드가 없어야 한다."""
        for name in ("write", "remove", "rename", "mkdir", "unlink", "put"):
            self.assertFalse(any(name in m for m in dir(AfcClient) if not m.startswith("__")), name)

    def test_read_dir_op_code(self):
        stream = FakeStream(afc_reply(OP_DATA, b""))
        AfcClient(stream).listdir("/")
        self.assertEqual(afc_sent_ops(stream.sent), [OP_READ_DIR])


if __name__ == "__main__":
    unittest.main()
