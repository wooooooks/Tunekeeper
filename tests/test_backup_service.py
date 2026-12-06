import csv
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from mutagen.id3 import ID3

from tunekeeper.app.backup_service import BackupOptions, BackupService
from tunekeeper.domain.backup import Outcome
from tunekeeper.domain.errors import DeviceDisconnectedError, InsufficientSpaceError
from tunekeeper.domain.models import Availability, DeviceInfo, Track
from tunekeeper.domain.tags import TagMode
from tests.test_storage import FAKE_AUDIO

DEVICE = DeviceInfo("UDID", "내 아이폰", "iPhone18,3", "27.2.1")


def track(pid, title, artist="JENNIE", album="앨범", size=None, path=None, availability=Availability.AVAILABLE,
          **kw):
    path = path if path is not None else f"/iTunes_Control/Music/F00/T{pid:03}.mp3"
    return Track(pid=pid, title=title, artist=artist, album=album, album_artist=kw.pop("album_artist", artist),
                 genre=kw.pop("genre", ""), year=kw.pop("year", None), track_number=None, track_count=None,
                 disc_number=None, disc_count=None, duration_ms=None,
                 file_size=size if size is not None else len(FAKE_AUDIO),
                 device_path=path if availability is Availability.AVAILABLE else None,
                 availability=availability, **kw)


class FakeSource:
    def __init__(self, files=None, fail_on=None, after_chunk=None):
        self.files = files or {}
        self.fail_on = fail_on
        self.after_chunk = after_chunk
        self.reads = []

    def copy_to(self, path, out, limit=None, on_progress=None):
        self.reads.append(path)
        if path == self.fail_on:
            raise DeviceDisconnectedError("케이블 빠짐")
        data = self.files.get(path, FAKE_AUDIO)
        for i in range(0, len(data), 1000):
            out.write(data[i:i + 1000])
            if on_progress:
                on_progress(len(data[i:i + 1000]))
            if self.after_chunk:
                self.after_chunk()
        return len(data)


class BackupServiceTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name, "backup")
        self.opts = BackupOptions(self.root)

    def tearDown(self):
        self._td.cleanup()

    def run_backup(self, tracks, source=None, opts=None, **kw):
        return BackupService(source or FakeSource(), DEVICE, opts or self.opts, **kw).run(tracks)

    def outcomes(self, result):
        return {r.track.pid: r.outcome for r in result.results}

    def test_first_run_then_rerun_skips(self):
        tracks = [track(1, "You & Me"), track(2, "Solo"),
                  track(3, "스트리밍", availability=Availability.APPLE_MUSIC)]
        r1 = self.run_backup(tracks)
        self.assertEqual(self.outcomes(r1), {1: Outcome.COPIED, 2: Outcome.COPIED, 3: Outcome.APPLE_MUSIC})
        f = self.root / "JENNIE" / "앨범" / "JENNIE - You & Me.mp3"
        self.assertTrue(f.is_file())
        self.assertEqual(str(ID3(f)["TIT2"]), "You & Me")
        self.assertEqual(list(self.root.rglob("*.part")), [])

        src = FakeSource()
        r2 = self.run_backup(tracks, src)
        self.assertEqual(self.outcomes(r2), {1: Outcome.SKIPPED, 2: Outcome.SKIPPED, 3: Outcome.APPLE_MUSIC})
        self.assertEqual(src.reads, [])          # 다시 받지 않음

    def test_info_change_updates_tags_and_moves_without_download(self):
        self.run_backup([track(1, "옛 제목")])
        src = FakeSource()
        r = self.run_backup([track(1, "새 제목")], src)
        res = r.results[0]
        self.assertEqual(res.outcome, Outcome.UPDATED)
        self.assertEqual(src.reads, [])
        self.assertEqual(res.moved_from, "JENNIE/앨범/JENNIE - 옛 제목.mp3")
        new = self.root / "JENNIE" / "앨범" / "JENNIE - 새 제목.mp3"
        self.assertTrue(new.is_file())
        self.assertFalse((self.root / res.moved_from).exists())
        self.assertEqual(str(ID3(new)["TIT2"]), "새 제목")

    def test_artist_change_removes_empty_old_folders(self):
        self.run_backup([track(1, "곡", artist="옛가수")])
        self.run_backup([track(1, "곡", artist="새가수")])
        self.assertFalse((self.root / "옛가수").exists())

    def test_device_file_changed_redownloads_and_removes_old(self):
        self.run_backup([track(1, "곡")])
        bigger = FAKE_AUDIO + b"\x00" * 10
        p = "/iTunes_Control/Music/F00/T001.mp3"
        r = self.run_backup([track(1, "곡", size=len(bigger))], FakeSource({p: bigger}))
        self.assertEqual(r.results[0].outcome, Outcome.COPIED)
        self.assertEqual(len(list(self.root.rglob("*.mp3"))), 1)

    def test_user_deleted_file_is_redownloaded(self):
        self.run_backup([track(1, "곡")])
        (self.root / "JENNIE" / "앨범" / "JENNIE - 곡.mp3").unlink()
        self.assertEqual(self.run_backup([track(1, "곡")]).results[0].outcome, Outcome.COPIED)

    def test_same_name_gets_number_and_foreign_file_untouched(self):
        foreign = self.root / "JENNIE" / "앨범" / "JENNIE - 곡.mp3"
        foreign.parent.mkdir(parents=True)
        foreign.write_bytes(b"user file")
        r = self.run_backup([track(1, "곡"), track(2, "곡")])
        self.assertEqual([x.rel_path for x in r.results],
                         ["JENNIE/앨범/JENNIE - 곡 (2).mp3", "JENNIE/앨범/JENNIE - 곡 (3).mp3"])
        self.assertEqual(foreign.read_bytes(), b"user file")
        r2 = self.run_backup([track(1, "곡"), track(2, "곡")])      # 다시 돌려도 번호가 유지됨
        self.assertEqual({x.outcome for x in r2.results}, {Outcome.SKIPPED})

    def test_size_mismatch_fails_without_leftovers(self):
        r = self.run_backup([track(1, "곡", size=999999)])
        self.assertEqual(r.results[0].outcome, Outcome.FAILED)
        self.assertIn("크기", r.results[0].message)
        self.assertEqual([p for p in self.root.rglob("*") if p.is_file() and ".tunekeeper" not in p.parts], [])

    def test_disconnect_stops_and_marks_rest(self):
        tracks = [track(1, "a"), track(2, "b"), track(3, "c")]
        r = self.run_backup(tracks, FakeSource(fail_on=tracks[1].device_path))
        self.assertEqual(self.outcomes(r), {1: Outcome.COPIED, 2: Outcome.NOT_RUN, 3: Outcome.NOT_RUN})
        self.assertIn("케이블", r.stopped_reason)
        self.assertEqual(list(self.root.rglob("*.part")), [])

    def test_cancel_mid_file(self):
        cancel = threading.Event()
        r = self.run_backup([track(1, "a"), track(2, "b")], FakeSource(after_chunk=cancel.set), cancel=cancel)
        self.assertEqual(self.outcomes(r), {1: Outcome.NOT_RUN, 2: Outcome.NOT_RUN})
        self.assertEqual(list(self.root.rglob("*.mp3*")), [])
        self.assertTrue(Path(r.report_path).is_file())

    def test_insufficient_space(self):
        free = mock.Mock(free=1024)
        with mock.patch("tunekeeper.app.backup_service.shutil.disk_usage", return_value=free):
            with self.assertRaises(InsufficientSpaceError):
                self.run_backup([track(1, "a")])

    def test_progress_reports_bytes(self):
        events = []
        self.run_backup([track(1, "a"), track(2, "b")], on_progress=events.append)
        last = events[-1]
        self.assertEqual((last.index, last.total), (2, 2))
        self.assertEqual(last.bytes_done, last.bytes_total)
        self.assertEqual(last.bytes_total, 2 * len(FAKE_AUDIO))

    def test_tag_mode_change_retags(self):
        self.run_backup([track(1, "a")], opts=BackupOptions(self.root, tag_mode=TagMode.FILL_EMPTY))
        r = self.run_backup([track(1, "a")])
        self.assertEqual(r.results[0].outcome, Outcome.UPDATED)

    def test_custom_record_dir_report_and_csv(self):
        rec = Path(self._td.name, "기록")
        t = replace(track(1, "a"), play_count=7, rating=80)
        r = self.run_backup([t, track(2, "b", availability=Availability.APPLE_MUSIC)],
                            opts=BackupOptions(self.root, record_dir=rec))
        self.assertFalse((self.root / ".tunekeeper").exists())
        self.assertTrue((rec / "state.db").is_file())
        report = Path(r.report_path).read_text(encoding="utf-8-sig")
        self.assertIn("새로 받음 1", report)
        self.assertIn("태그 곡명: '' → 'a'", report)
        with open(r.play_info_path, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual((rows[0]["재생 횟수"], rows[0]["별점(0~5)"]), ("7", "4"))
        self.assertEqual(rows[1]["상태"], Outcome.APPLE_MUSIC.value)

    def test_fingerprint_tamper_counts_as_info_change(self):
        """AC 확인 시나리오: 이력의 태그 요약값을 바꾸면 '정보 변경'으로 처리된다."""
        self.run_backup([track(1, "a"), track(2, "b")])
        con = sqlite3.connect(self.root / ".tunekeeper" / "state.db")
        con.execute("update backups set fingerprint='x' where pid=1")
        con.commit()
        con.close()
        r = self.run_backup([track(1, "a"), track(2, "b")])
        self.assertEqual(self.outcomes(r), {1: Outcome.UPDATED, 2: Outcome.SKIPPED})


def mp3_audio(seconds: float) -> bytes:
    """재생 시간이 읽히는 진짜 MP3 프레임 (128kbps, 44.1kHz)."""
    return (b"\xff\xfb\x90\x00" + b"\x00" * 413) * int(seconds * 44100 / 1152)


class RelinkTest(unittest.TestCase):
    """아이폰에서 지웠다 다시 넣어 번호가 바뀐 곡은 다시 받지 않고 기존 백업과 연결한다."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name, "backup")
        self.opts = BackupOptions(self.root)
        self.a3, self.a4 = mp3_audio(180), mp3_audio(240)

    def tearDown(self):
        self._td.cleanup()

    def t(self, pid, title, secs, **kw):
        size = len(self.a3 if secs < 200 else self.a4)
        return replace(track(pid, title, size=size, path=f"/M/T{pid}.mp3", **kw), duration_ms=int(secs * 1000))

    def src(self, *pids_secs):
        return FakeSource({f"/M/T{p}.mp3": (self.a3 if s < 200 else self.a4) for p, s in pids_secs})

    def run_backup(self, tracks, source, device_pids=None):
        return BackupService(source, DEVICE, self.opts, device_pids=device_pids).run(tracks)

    def files(self):
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*.mp3"))

    def test_new_pid_relinked_without_download_or_duplicate(self):
        from tunekeeper.app.backup_service import plan_statuses
        from tunekeeper.domain.backup import PlanStatus
        self.run_backup([self.t(1, "Solo", 180), self.t(2, "You & Me", 240)], self.src((1, 180), (2, 240)))
        before = self.files()
        moved = [self.t(11, "solo", 180.5), self.t(12, "You & Me", 240, album="새 앨범")]   # 번호 바뀜
        st = plan_statuses(moved, self.opts)
        self.assertEqual(st, {11: PlanStatus.CHANGED, 12: PlanStatus.CHANGED})      # '새 곡'이 아님
        src = FakeSource()
        r = self.run_backup(moved, src)
        self.assertEqual(src.reads, [])                                              # 다시 받지 않음
        self.assertEqual(r.relinked, 2)
        self.assertEqual({x.outcome for x in r.results}, {Outcome.UPDATED})
        self.assertTrue(all(x.message.startswith("아이폰에 다시 넣은 곡") for x in r.results))
        self.assertEqual(len(self.files()), 2)                                       # 중복 없음
        self.assertNotEqual(self.files(), before)                                    # 새 앨범 폴더로 이동
        self.assertIn("JENNIE/새 앨범/JENNIE - You & Me.mp3", self.files())
        r2 = self.run_backup(moved, FakeSource())
        self.assertEqual({x.outcome for x in r2.results}, {Outcome.SKIPPED})

    def test_different_length_or_ambiguous_not_relinked(self):
        self.run_backup([self.t(1, "Solo", 180), self.t(2, "Solo", 180, artist="JENNIE", album="B")],
                        self.src((1, 180), (2, 180)))
        r = self.run_backup([self.t(11, "Solo", 180)], self.src((11, 180)))          # 후보 둘 → 연결 안 함
        self.assertEqual((r.relinked, r.results[0].outcome), (0, Outcome.COPIED))

    def test_length_mismatch_downloads(self):
        self.run_backup([self.t(1, "Solo", 180)], self.src((1, 180)))
        r = self.run_backup([self.t(11, "Solo", 240)], self.src((11, 240)))
        self.assertEqual((r.relinked, r.results[0].outcome), (0, Outcome.COPIED))

    def test_song_still_on_device_is_never_taken(self):
        self.run_backup([self.t(1, "Solo", 180)], self.src((1, 180)))
        # 1번은 아이폰에 그대로 있고(일부만 골라 백업), 같은 곡이 11번으로 하나 더 있음
        r = self.run_backup([self.t(11, "Solo", 180)], self.src((11, 180)), device_pids={1, 11})
        self.assertEqual((r.relinked, r.results[0].outcome), (0, Outcome.COPIED))


if __name__ == "__main__":
    unittest.main()
