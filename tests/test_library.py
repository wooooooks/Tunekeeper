import plistlib
import struct
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tunekeeper.app.library_service import read_library, scan_device, summarize
from tunekeeper.device.afc import OP_DATA, OP_FILE_OPEN_RES
from tunekeeper.domain.errors import DeviceNotFoundError, DeviceNotTrustedError, LibraryReadError
from tunekeeper.domain.models import Availability
from tunekeeper.library.media_db import apple_time, load_tracks
from tests.fakes import FakeStream, afc_reply, afc_status, lockdown_reply, make_media_db, mux_reply


class MediaDbTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.db = make_media_db(Path(self._td.name, "MediaLibrary.sqlitedb"))

    def tearDown(self):
        self._td.cleanup()

    def tracks(self):
        return {t.pid: t for t in load_tracks(self.db)}

    def test_only_music_items(self):
        self.assertEqual(sorted(self.tracks()), [1, 2, 3, 4, 5])

    def test_full_track_mapping(self):
        t = self.tracks()[1]
        self.assertEqual((t.title, t.artist, t.album, t.album_artist, t.genre), ("노래1", "가수A", "앨범1", "가수A", "K-Pop"))
        self.assertEqual((t.year, t.track_number, t.track_count, t.disc_number), (2024, 2, 10, 1))
        self.assertEqual(t.device_path, "/iTunes_Control/Music/F06/ABCD.mp3")
        self.assertEqual((t.file_size, t.play_count, t.rating), (5000, 3, 80))
        self.assertEqual(t.availability, Availability.AVAILABLE)
        self.assertEqual(t.date_added, datetime(2026, 6, 25, 11, 3, 15, tzinfo=timezone.utc))
        self.assertEqual(t.missing_fields, [])

    def test_empty_fields_become_none_and_are_reported(self):
        t = self.tracks()[2]
        self.assertEqual((t.year, t.track_number, t.rating, t.date_added, t.date_played), (None,) * 5)
        self.assertEqual(t.missing_fields, ["아티스트", "앨범", "연도", "장르", "트랙 번호"])

    def test_availability(self):
        tr = self.tracks()
        self.assertEqual(tr[3].availability, Availability.APPLE_MUSIC)
        self.assertEqual(tr[4].availability, Availability.NO_FILE)
        self.assertEqual(tr[5].availability, Availability.APPLE_MUSIC)  # AFC로 못 가는 다운로드 영역
        self.assertIsNone(tr[5].device_path)
        self.assertFalse(tr[3].is_backupable)

    def test_bad_db(self):
        bad = Path(self._td.name, "bad.sqlitedb")
        bad.write_bytes(b"not a database" * 100)
        with self.assertRaises(LibraryReadError):
            load_tracks(bad)
        with self.assertRaises(LibraryReadError):
            load_tracks(Path(self._td.name, "none.sqlitedb"))

    def test_apple_time(self):
        self.assertIsNone(apple_time(0))
        self.assertEqual(apple_time(86400), datetime(2001, 1, 2, tzinfo=timezone.utc))


class SummaryTest(unittest.TestCase):
    def test_summarize(self):
        with tempfile.TemporaryDirectory() as td:
            tracks = load_tracks(make_media_db(Path(td, "db")))
        s = summarize(tracks)
        self.assertEqual(s.total, 5)
        self.assertEqual(s.by_availability, {Availability.AVAILABLE: 2, Availability.APPLE_MUSIC: 2,
                                             Availability.NO_FILE: 1})
        self.assertEqual(s.backupable_bytes, 8000)
        self.assertEqual(s.missing_fields, {"아티스트": 1, "앨범": 1, "연도": 1, "장르": 1, "트랙 번호": 1})


class FakeAfc:
    """read_library 가 쓰는 두 메서드만 흉내 낸다."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def exists(self, path):
        return path in self.files

    def copy_to(self, path, out, limit=None, on_progress=None):
        out.write(self.files[path])
        return len(self.files[path])


class FakeSession:
    def __init__(self, files):
        self.afc = FakeAfc(files)


class ReadLibraryTest(unittest.TestCase):
    def test_copies_db_without_wal_and_reads(self):
        with tempfile.TemporaryDirectory() as td:
            data = make_media_db(Path(td, "db")).read_bytes()
        tracks = read_library(FakeSession({"/iTunes_Control/iTunes/MediaLibrary.sqlitedb": data}))
        self.assertEqual(len(tracks), 5)

    def test_empty_db_file(self):
        with self.assertRaises(LibraryReadError):
            read_library(FakeSession({"/iTunes_Control/iTunes/MediaLibrary.sqlitedb": b""}))


def scripted_connector(*streams):
    queue = list(streams)
    return lambda: queue.pop(0)


def device_list(udid="U1"):
    return mux_reply({"DeviceList": [{"DeviceID": 5, "Properties": {"SerialNumber": udid,
                                                                    "ConnectionType": "USB"}}]})


class ScanDeviceTest(unittest.TestCase):
    """세션 전체 흐름: 가짜 usbmux 연결 3개(제어, lockdown, AFC)를 순서대로 돌려준다."""

    def test_full_scan(self):
        with tempfile.TemporaryDirectory() as td:
            db = make_media_db(Path(td, "db")).read_bytes()
        pair = {"HostID": "H", "SystemBUID": "B", "HostCertificate": b"", "HostPrivateKey": b""}
        control = FakeStream(device_list(), mux_reply({"PairRecordData": plistlib.dumps(pair)}))
        lockdown = FakeStream(mux_reply({"Number": 0}),
                              lockdown_reply({"SessionID": "S", "EnableSessionSSL": False}),
                              lockdown_reply({"Value": "내 아이폰"}), lockdown_reply({"Value": "iPhone18,3"}),
                              lockdown_reply({"Value": "27.2.1"}), lockdown_reply({"Port": 50000}))
        afc = FakeStream(mux_reply({"Number": 0}),
                         afc_reply(OP_FILE_OPEN_RES, struct.pack("<Q", 1)), afc_reply(OP_DATA, db),
                         afc_reply(OP_DATA, b""), afc_status(0),
                         afc_status(8), afc_status(8))  # -wal, -shm 없음
        scan = scan_device(connector=scripted_connector(control, lockdown, afc))
        self.assertEqual((scan.device.name, scan.device.ios_version), ("내 아이폰", "27.2.1"))
        self.assertEqual(scan.summary.by_availability[Availability.AVAILABLE], 2)
        self.assertTrue(control.closed and lockdown.closed and afc.closed)

    def test_no_device(self):
        connector = scripted_connector(FakeStream(mux_reply({"DeviceList": []})))
        with self.assertRaises(DeviceNotFoundError):
            scan_device(connector=connector)

    def test_untrusted_device(self):
        connector = scripted_connector(FakeStream(device_list(), mux_reply({"Number": 2})))
        with self.assertRaises(DeviceNotTrustedError):
            scan_device(connector=connector)


if __name__ == "__main__":
    unittest.main()
