import tempfile
import threading
import time
import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tunekeeper.app import settings_service
from tunekeeper.app.backup_service import (BackupOptions, BackupService, default_selection, free_space,
                                           plan_statuses)
from tunekeeper.app.library_service import LibraryScan
from tunekeeper.domain.backup import BackupResult, Outcome, PlanStatus
from tunekeeper.domain.models import Availability
from tunekeeper.domain.settings import AppSettings
from tunekeeper.domain.tags import TagMode
from tunekeeper.storage import settings_store
from tunekeeper.ui import widgets
from tunekeeper.ui.list_model import (FILTERS, filter_labels, human_size, selection_summary,
                                      sort_tracks, visible_tracks)
from tests.test_backup_service import DEVICE, FakeSource, track


class PlanStatusTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.opts = BackupOptions(Path(self._td.name, "b"))
        self.tracks = [track(1, "a"), track(2, "b"), track(3, "s", availability=Availability.APPLE_MUSIC),
                       track(4, "x", availability=Availability.NO_FILE)]

    def tearDown(self):
        self._td.cleanup()

    def test_before_any_backup(self):
        s = plan_statuses(self.tracks, self.opts)
        self.assertEqual(s, {1: PlanStatus.NEW, 2: PlanStatus.NEW, 3: PlanStatus.APPLE_MUSIC, 4: PlanStatus.NO_FILE})
        self.assertFalse(self.opts.resolved_record_dir.exists())     # 상태 계산은 폴더를 만들지 않는다
        self.assertEqual(plan_statuses(self.tracks, None), s)

    def test_after_backup_and_info_change(self):
        BackupService(FakeSource(), DEVICE, self.opts).run(self.tracks[:2])
        changed = [track(1, "a 새 제목"), self.tracks[1]]
        s = plan_statuses(changed, self.opts)
        self.assertEqual(s, {1: PlanStatus.CHANGED, 2: PlanStatus.BACKED_UP})
        self.assertEqual(default_selection(s), {1})

    def test_default_selection(self):
        s = {1: PlanStatus.NEW, 2: PlanStatus.CHANGED, 3: PlanStatus.BACKED_UP, 4: PlanStatus.APPLE_MUSIC}
        self.assertEqual(default_selection(s), {1, 2})
        self.assertFalse(PlanStatus.APPLE_MUSIC.selectable)

    def test_free_space_for_missing_folder(self):
        self.assertGreater(free_space(Path(self._td.name, "없는", "폴더")), 0)


class SettingsTest(unittest.TestCase):
    def test_roundtrip_and_corrupt(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td, "sub", "config.json")
            self.assertEqual(settings_store.load(p), AppSettings())
            s = AppSettings(backup_dir="D:/음악 백업", record_dir="", tag_mode=TagMode.FILL_EMPTY)
            settings_store.save(p, s)
            self.assertEqual(settings_store.load(p), s)
            p.write_text("{깨진 json", encoding="utf-8")
            self.assertEqual(settings_store.load(p), AppSettings())

    def test_to_options(self):
        o = settings_service.to_options(AppSettings(backup_dir="D:/b"))
        self.assertEqual(o.resolved_record_dir, Path("D:/b/.tunekeeper"))
        o2 = settings_service.to_options(AppSettings(backup_dir="D:/b", record_dir="E:/rec"))
        self.assertEqual(o2.resolved_record_dir, Path("E:/rec"))

    def test_app_data_dir_uses_appdata(self):
        with mock.patch.dict("os.environ", {"APPDATA": "C:/AD"}):
            self.assertEqual(settings_service.settings_path(), Path("C:/AD/TuneKeeper/config.json"))


class ListModelTest(unittest.TestCase):
    def test_filter_and_summary(self):
        tracks = [track(1, "Love Attack", artist="가수A"), track(2, "Solo", artist="JENNIE"),
                  track(3, "Stream", availability=Availability.APPLE_MUSIC)]
        st = {1: PlanStatus.NEW, 2: PlanStatus.BACKED_UP, 3: PlanStatus.APPLE_MUSIC}
        self.assertEqual([t.pid for t in visible_tracks(tracks, st, "love 가수a")], [1])
        self.assertEqual([t.pid for t in visible_tracks(tracks, st, "", FILTERS[1][1])], [1])
        self.assertEqual([t.pid for t in visible_tracks(tracks, st, "", FILTERS[3][1])], [2])
        self.assertEqual(filter_labels(st), ["전체 3", "새 곡 1", "정보 변경 0", "백업됨 1"])
        count, size = selection_summary(tracks, st, {1, 2, 3})
        self.assertEqual((count, size), (2, tracks[0].file_size))   # 백업된 곡은 용량에서 제외

    def test_sort(self):
        tracks = [track(1, "b", size=300), track(2, "a", size=100),
                  track(3, "c", availability=Availability.APPLE_MUSIC)]
        st = {1: PlanStatus.BACKED_UP, 2: PlanStatus.NEW, 3: PlanStatus.APPLE_MUSIC}
        self.assertEqual([t.pid for t in sort_tracks(tracks, st, None)], [1, 2, 3])
        self.assertEqual([t.pid for t in sort_tracks(tracks, st, "title")], [2, 1, 3])
        self.assertEqual([t.pid for t in sort_tracks(tracks, st, "status")], [2, 1, 3])
        self.assertEqual([t.pid for t in sort_tracks(tracks, st, "size", descending=True)], [1, 2, 3])

    def test_human_size(self):
        self.assertEqual(human_size(1536), "2 KB")
        self.assertEqual(human_size(5 * 1024**2), "5.0 MB")
        self.assertEqual(human_size(int(1.03 * 1024**3)), "1.03 GB")


class MainWindowSmokeTest(unittest.TestCase):
    """실제 창을 띄우고 가짜 기기/백업으로 흐름을 확인한다 (화면은 잠깐 나타났다 닫힌다)."""

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        widgets.apply_styles(self.root)
        self._td = tempfile.TemporaryDirectory()
        cfg = Path(self._td.name, "config.json")
        settings_store.save(cfg, AppSettings(backup_dir=str(Path(self._td.name, "backup"))))
        self.tracks = [track(1, "a"), track(2, "b"), track(3, "s", availability=Availability.APPLE_MUSIC)]
        self.backup_calls = []
        patches = [
            mock.patch.object(settings_service, "settings_path", return_value=cfg),
            mock.patch("tunekeeper.ui.main_window.scan_device", return_value=LibraryScan(DEVICE, self.tracks)),
            mock.patch("tunekeeper.ui.main_window.backup_from_device", side_effect=self.fake_backup),
            mock.patch("tunekeeper.ui.main_window.ResultDialog"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        from tunekeeper.ui.main_window import MainWindow
        self.win = MainWindow(self.root)

    def tearDown(self):
        self.root.destroy()
        self._td.cleanup()

    def fake_backup(self, options, pids, udid=None, on_progress=None, cancel=None):
        self.backup_calls.append(set(pids))
        tracks = [t for t in self.tracks if t.pid in pids]
        return BackupService(FakeSource(), DEVICE, options, on_progress, cancel).run(tracks)

    def pump(self, until, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if until():
                return
            time.sleep(0.02)
        self.fail("시간 초과")

    def test_scan_select_backup_flow(self):
        self.pump(lambda: self.win.scan is not None)
        tree = self.win.tree
        self.assertEqual(len(tree.get_children()), 3)
        self.assertEqual(self.win.row_check(1), "on")       # 새 곡은 자동 체크
        self.assertEqual(self.win.row_check(3), "na")       # Apple Music 은 체크 불가
        self.assertEqual(tree.set("3", "size"), "—")
        self.win._toggle([3])
        self.assertNotIn(3, self.win.checked)
        self.win._toggle([2])                                # 2번 해제
        self.assertEqual(self.win.checked, {1})

        self.win.start_backup()
        self.pump(lambda: not self.win._busy and self.backup_calls)
        self.assertEqual(self.backup_calls, [{1}])
        self.assertEqual(self.win.statuses[1], PlanStatus.BACKED_UP)
        self.assertEqual(self.win.statuses[2], PlanStatus.NEW)
        self.assertEqual(self.win.checked, {2})              # 완료 후 다시 '새 곡'만 체크
        self.assertTrue(self.win.status_text.startswith("백업 완료"), self.win.status_text)
        self.assertEqual(self.win.filter_seg.options, ["전체 3", "새 곡 1", "정보 변경 0", "백업됨 1"])

    def test_search_filter(self):
        self.pump(lambda: self.win.scan is not None)
        self.win.search.set_query("b")
        self.assertEqual(self.win.tree.get_children(), ("2",))
        self.win.search.set_query("")
        self.win.on_filter(1)                                # 새 곡만
        self.assertEqual(self.win.tree.get_children(), ("1", "2"))
        self.win.on_sort("title")
        self.win.on_sort("title")                            # 두 번째 클릭: 내림차순
        self.assertEqual(self.win.tree.get_children(), ("2", "1"))

    def test_scan_error_shows_empty_state(self):
        self.pump(lambda: self.win.scan is not None)
        from tunekeeper.domain.errors import DeviceLockedError
        with mock.patch("tunekeeper.ui.main_window.scan_device", side_effect=DeviceLockedError()):
            self.win.refresh_device()
            self.pump(lambda: not self.win._busy)
        self.assertIsNone(self.win.scan)
        self.assertIn("잠겨", self.win.empty_msg.cget("text"))
        self.assertTrue(self.win.empty.winfo_manager())

    def test_toolbar_logo_uses_app_icon_or_falls_back(self):
        self.win.icon_dir = Path(__file__).resolve().parent.parent / "assets"
        self.assertTrue(self.win._app_logo(self.root, "#FFFFFF").cget("image"))
        self.win.icon_dir = Path(self._td.name)                     # 이미지 없음 → 음표 기호
        logo = self.win._app_logo(self.root, "#FFFFFF")
        self.assertFalse(logo.cget("image"))
        self.assertTrue(logo.cget("text"))

    def test_search_placeholder_is_not_a_query(self):
        self.pump(lambda: self.win.scan is not None)
        self.assertEqual(self.win.search.query, "")
        self.assertEqual(len(self.win.tree.get_children()), 3)


class IconTest(unittest.TestCase):
    def test_apply_icon_real_and_missing(self):
        from tunekeeper.ui.main_window import apply_icon
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        root.withdraw()
        try:
            assets = Path(__file__).resolve().parent.parent / "assets"
            self.assertTrue(apply_icon(root, assets / "icon.ico", assets / "icon.png"))
            self.assertFalse(apply_icon(root, Path("없음.ico"), Path("없음.png")))   # 없어도 예외 없음
            bad = Path(tempfile.mkdtemp(), "bad.png")
            bad.write_bytes(b"not an image")
            self.assertFalse(apply_icon(root, None, bad))                           # 깨진 파일도 예외 없음
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
