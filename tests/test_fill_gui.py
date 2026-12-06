"""정보 채우기 화면: 표시 규칙 + 실제 창을 띄워 찾기 → 팝업 확정 → 저장 → 되돌리기 흐름 (가짜 HTTP)."""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from tunekeeper.app import settings_service
from tunekeeper.app.fill_service import FillItem, FillTarget
from tunekeeper.domain.errors import DeviceNotFoundError
from tunekeeper.domain.fill import FillStatus
from tunekeeper.domain.settings import AppSettings
from tunekeeper.domain.tags import TagValues
from tunekeeper.storage import settings_store, tagging
from tunekeeper.ui import fill_model as fm
from tunekeeper.ui import widgets
from tunekeeper.ui.fill_dialog import parse_pair
from tests.test_fill import BAM, BAM_LYRICS, SHUT, FakeHttp, JPEG, service, tagged


def item(name, status=FillStatus.PENDING, checked=False, **kw):
    it = FillItem(path=Path(name), query_title=kw.pop("title", ""), query_artist="", status=status,
                  checked=checked, **kw)
    return it


class FillModelTest(unittest.TestCase):
    def test_labels_visible_summary(self):
        items = [item("a.mp3", FillStatus.AUTO, True, values=TagValues(title="Shut Down")),
                 item("b.mp3", FillStatus.REVIEW), item("c.mp3", FillStatus.NOT_FOUND),
                 item("d.mp3", FillStatus.ERROR), item("e.mp3", FillStatus.SAVED)]
        self.assertEqual(fm.filter_labels(items), ["전체 5", "확인 필요 1", "찾지 못함 2", "저장됨 1"])
        self.assertEqual(fm.visible(items, "shut", None), [0])
        self.assertEqual(fm.visible(items, "", {FillStatus.NOT_FOUND, FillStatus.ERROR}), [2, 3])
        self.assertEqual(fm.summary(items), "5곡 · 저장할 곡 1곡 · 확인 필요 1곡")
        self.assertEqual([fm.check_kind(i) for i in items], ["on", "off", "na", "na", "na"])
        self.assertEqual(fm.review_order(items, [0, 2]), [1])
        self.assertIn("정보 찾기", fm.summary([item("x.mp3")]))

    def test_lyrics_mark(self):
        self.assertEqual(fm.lyrics_mark(item("a", existing_lyrics="x"), True), "기존")
        self.assertEqual(fm.lyrics_mark(item("a", lyrics="x"), True), "✓")
        self.assertEqual(fm.lyrics_mark(item("a", lyrics="x"), False), "")

    def test_backup_folder_shows_existing_values(self):
        it = item("a.mp3", values=TagValues(title="Through the Night", album="X", track_number=1, track_count=1),
                  file_tags={"곡명": "밤편지", "트랙 번호": "3/7"})
        row = fm.row_values(FillTarget(Path("."), True, [it]), it, True)
        self.assertEqual(row[1:4], ("밤편지", "", "X"))
        row = fm.row_values(FillTarget(Path("."), False, [it]), it, True)
        self.assertEqual(row[1], "Through the Night")

    def test_parse_pair(self):
        self.assertEqual(parse_pair("2 / 8"), (2, 8))
        self.assertEqual(parse_pair("3"), (3, None))
        self.assertEqual(parse_pair(""), (None, None))


class FillPageSmokeTest(unittest.TestCase):
    """실제 창을 띄우고 가짜 검색 서버로 흐름을 확인한다."""

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        widgets.apply_styles(self.root)
        self._td = tempfile.TemporaryDirectory()
        base = Path(self._td.name)
        self.music = base / "music"
        self.music.mkdir()
        tagged(self.music / "BLACKPINK - Shut Down.mp3")
        tagged(self.music / "track01.mp3", "밤편지", "아이유")
        self.cfg = base / "config.json"
        settings_store.save(self.cfg, AppSettings(fill_dir=str(self.music)))
        self.undo = base / "undo"
        http = FakeHttp(itunes={"BLACKPINK Shut Down": [SHUT], "아이유 밤편지": [BAM]},
                        lrclib={("Through the Night", "IU"): BAM_LYRICS})   # 가사 DB로는 같은 곡 확인 불가
        self.svc = service(http)
        self.http = http
        patches = [
            mock.patch.object(settings_service, "settings_path", return_value=self.cfg),
            mock.patch("tunekeeper.ui.main_window.scan_device", side_effect=DeviceNotFoundError()),
            mock.patch("tunekeeper.ui.fill_page.messagebox.askyesno", return_value=True),
            mock.patch("tunekeeper.ui.fill_page.messagebox.showinfo"),
            mock.patch("tunekeeper.ui.fill_page.FillResultDialog"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        from tunekeeper.ui.fill_page import FillPage
        from tunekeeper.ui.main_window import MainWindow
        self.win = MainWindow(self.root, fill_page_factory=lambda parent, **kw: FillPage(
            parent, service=self.svc, undo_root=self.undo, **kw))

    def tearDown(self):
        self.root.destroy()
        self._td.cleanup()

    def pump(self, until, timeout=8.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if until():
                return
            time.sleep(0.02)
        self.fail("시간 초과")

    def test_find_review_save_undo(self):
        win = self.win
        win.mode_seg.select(1)
        win.on_mode(1)
        page = win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        self.assertEqual(len(page.items), 2)
        self.assertEqual(win.backup_page.winfo_manager(), "")

        # 새 음원 폴더라 열자마자 자동으로 찾는다
        self.pump(lambda: not page.busy and all(i.status is not FillStatus.PENDING for i in page.items))
        st = {i.name: i.status for i in page.items}
        self.assertEqual(st, {"BLACKPINK - Shut Down.mp3": FillStatus.AUTO, "track01.mp3": FillStatus.REVIEW})
        self.assertEqual(page.tree.item("1", "values")[6], "확인 필요")

        win.search.set_query("밤편")                         # 툴바 검색이 이 화면 목록을 거른다
        self.assertEqual(page.tree.get_children(), ("1",))
        win.search.clear()

        page.review()
        dlg = page.dialog
        self.assertIsNotNone(dlg)
        self.assertEqual(dlg.entries["title"].get(), "밤편지")
        self.assertEqual(dlg.entries["album"].get(), "Through the Night")
        dlg.lyr_text.delete("1.0", "end")
        dlg.lyr_text.insert("1.0", "붙여넣은 가사")
        dlg.confirm()                                       # 마지막 곡 → 팝업 닫힘
        self.assertIsNone(page.dialog)
        it = page.items[1]
        self.assertEqual((it.status, it.checked, it.lyrics_edited), (FillStatus.CONFIRMED, True, True))

        page.save()
        self.pump(lambda: not page.busy and page.last_result is not None)
        self.assertEqual(len(page.last_result.saved), 2)
        names = sorted(p.name for p in self.music.glob("*.mp3"))
        self.assertEqual(names, ["BLACKPINK - Shut Down.mp3", "아이유 - 밤편지.mp3"])
        p = self.music / "아이유 - 밤편지.mp3"
        self.assertEqual(tagging.read_lyrics(p), "붙여넣은 가사")
        self.assertEqual(tagging.read_art(p), JPEG)
        self.assertEqual(page.tree.item("1", "values")[6], "저장됨")

        with mock.patch("tunekeeper.ui.fill_page.messagebox.showinfo") as info:
            page.undo(page.last_result.undo_folder)
            self.pump(lambda: info.called)
        self.pump(lambda: not page.busy and page.target and page.target.items[0].status is FillStatus.PENDING)
        names = sorted(p.name for p in self.music.glob("*.mp3"))
        self.assertEqual(names, ["BLACKPINK - Shut Down.mp3", "track01.mp3"])

        win.mode_seg.select(0)
        win.on_mode(0)
        self.assertEqual(page.winfo_manager(), "")
        self.assertEqual(win.backup_page.winfo_manager(), "pack")

    def test_popup_lyrics_choice_field_edit_and_pasted_art(self):
        from tests.test_fill import JPEG2, with_lyrics
        (self.music / ".tunekeeper").mkdir()                       # 백업 폴더
        z = with_lyrics(self.music / "z.mp3", "밤편지", "아이유", "옛 줄\r둘째 줄", album="원래 앨범")
        self.http.lrclib[("밤편지", "아이유")] = BAM_LYRICS
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        idx = next(i for i, it in enumerate(page.items) if it.name == "z.mp3")
        it = page.items[idx]
        page.open_dialog(page.shown(), idx)
        dlg = page.dialog
        self.assertEqual(dlg.lyr_seg.winfo_manager(), "pack")           # 기존 가사 → 선택 버튼
        self.assertEqual(dlg.lyr_text.get("1.0", "end").strip(), "옛 줄\n둘째 줄")   # CR도 줄바꿈으로
        self.pump(lambda: dlg.lyr_seg.options[1] == "가져온 가사")      # 팝업 열 때 이 곡만 찾음
        dlg.lyr_seg.select(1)
        dlg.on_lyrics_choice(1)
        self.assertIn("반딧불", dlg.lyr_text.get("1.0", "end"))
        self.assertEqual(page.tree.item(str(idx), "values")[5], "교체")
        dlg.on_lyrics_choice(0)
        self.assertIn("둘째 줄", dlg.lyr_text.get("1.0", "end"))
        dlg.lyr_seg.select(1)
        dlg.on_lyrics_choice(1)

        e = dlg.entries["album"]                                       # 회색(기존) 칸도 고칠 수 있음
        self.assertEqual((e.get(), dlg.src_lbls["album"].cget("text")), ("원래 앨범", "기존"))
        e.delete(0, "end")
        e.insert(0, "고친 앨범")
        dlg._mark("album")
        self.assertEqual(dlg.src_lbls["album"].cget("text"), "직접")
        dlg._reset_field("album")
        self.assertEqual((e.get(), dlg.src_lbls["album"].cget("text")), ("원래 앨범", "기존"))
        e.delete(0, "end")
        e.insert(0, "고친 앨범")
        dlg._mark("album")

        with mock.patch("tunekeeper.ui.fill_dialog.fill_service.clipboard_art", return_value=(JPEG2, b"")):
            dlg.paste_art()
        self.assertEqual(dlg.art_hint.cget("text"), "붙여넣은 이미지")
        page.dialog = dlg
        dlg.pos = dlg.order.index(idx)
        dlg.confirm()
        self.assertEqual(it.edited_fields, {"album"})
        for other in page.items:
            other.checked = other is it
        page.save()
        self.pump(lambda: not page.busy and page.last_result is not None)
        t = tagging.read_tags(z)
        self.assertEqual((t["곡명"], t["앨범"]), ("밤편지", "고친 앨범"))
        self.assertIn("반딧불", tagging.read_lyrics(z))
        self.assertEqual(tagging.read_art(z), JPEG2)

    def test_undo_one_song_then_rest_from_record(self):
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: not page.busy and page.target and all(
            i.status is not FillStatus.PENDING for i in page.items))
        for it in page.items:
            page.service.confirm(it)
        page.save()
        self.pump(lambda: not page.busy and page.last_result is not None)
        shut, bam = page.items
        self.assertEqual((shut.status, bam.status), (FillStatus.SAVED, FillStatus.SAVED))

        page.undo_items([bam])                                          # 오른쪽 클릭 → 이 곡만
        self.pump(lambda: not page.busy and page.items[1].status is FillStatus.PENDING)
        self.assertIs(page.items[0], shut)                              # 다른 곡 상태는 그대로
        self.assertEqual(shut.status, FillStatus.SAVED)
        self.assertEqual(sorted(p.name for p in self.music.glob("*.mp3")),
                         ["BLACKPINK - Shut Down.mp3", "track01.mp3"])

        from tunekeeper.ui.fill_page import UndoPickDialog
        rec = page.last_result.undo_folder
        dlg = UndoPickDialog(page, rec)                                 # 기록에서 남은 곡 고르기
        self.assertEqual(dlg.checked, {0})
        self.assertEqual(dlg.tree.item("1", "values")[1], "되돌림")
        dlg.toggle("1")                                                 # 되돌린 곡은 못 고름
        self.assertEqual(dlg.checked, {0})
        dlg.run()
        self.pump(lambda: not page.busy and page.items[0].status is FillStatus.PENDING)
        self.assertEqual(tagging.read_tags(self.music / "BLACKPINK - Shut Down.mp3")["곡명"], "")  # 원래 태그 없음
        from tunekeeper.app import fill_service
        self.assertEqual(fill_service.record_remaining(rec), (0, 2))

    def test_popup_asks_before_losing_edits(self):
        settings_store.save(self.cfg, AppSettings(fill_dir=str(self.music), fill_auto_find=False))
        self.win.settings = settings_store.load(self.cfg)
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        page.open_dialog(page.shown(), 0)
        dlg = page.dialog
        ask = "tunekeeper.ui.fill_dialog.messagebox.askyesnocancel"
        with mock.patch(ask) as q:                                   # 고친 게 없으면 묻지 않음
            dlg.go(1)
            q.assert_not_called()
        self.assertEqual(dlg.pos, 1)
        dlg.entries["album"].insert(0, "고친 앨범")
        with mock.patch(ask, return_value=None):                    # 취소 → 머묾
            dlg.go(-1)
        self.assertEqual((dlg.pos, dlg.entries["album"].get()), (1, "고친 앨범"))
        with mock.patch(ask, return_value=False):                   # 아니요 → 버리고 이동
            dlg.go(-1)
        self.assertEqual(dlg.pos, 0)
        self.assertNotEqual(page.items[1].values.album, "고친 앨범")
        dlg.go(1)
        dlg.entries["album"].insert(0, "고친 앨범")
        with mock.patch(ask, return_value=True):                    # 예 → 확정하고 이동
            dlg.go(-1)
        self.assertEqual((dlg.pos, page.items[1].values.album, page.items[1].status),
                         (0, "고친 앨범", FillStatus.CONFIRMED))
        dlg.lyr_text.insert("1.0", "새 가사")
        with mock.patch(ask, return_value=None):                    # 창 닫기도 묻는다
            dlg.close()
        self.assertIsNotNone(page.dialog)
        with mock.patch(ask, return_value=False):
            dlg.close()
        self.assertIsNone(page.dialog)

    def test_saved_song_reopened_for_editing(self):
        page_items = self._saved_page()
        page, it = page_items
        page.open_dialog(page.shown(), 0)
        dlg = page.dialog
        self.assertEqual(dlg.reopen_btn.winfo_manager(), "pack")
        self.assertFalse(dlg.confirm_btn.enabled)
        dlg.reopen()
        self.assertEqual(it.status, FillStatus.REVIEW)
        self.assertEqual(dlg.reopen_btn.winfo_manager(), "")
        self.assertTrue(dlg.confirm_btn.enabled)
        self.assertEqual(dlg.entries["title"].get(), "Shut Down")

    def _saved_page(self):
        """한 곡을 저장한 뒤 폴더를 다시 연 상태 (저장한 곡은 '저장됨')."""
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: not page.busy and page.target and all(
            i.status is not FillStatus.PENDING for i in page.items))
        for it in page.items:
            it.checked = it.name.startswith("BLACKPINK")
        page.save()
        self.pump(lambda: not page.busy and page.last_result is not None)
        page.load_folder(self.music)
        self.pump(lambda: not page.busy and page.target and page.items[0].status is FillStatus.SAVED
                  and page.items[1].status is not FillStatus.PENDING)
        self.assertEqual(page.items[1].status, FillStatus.REVIEW)        # 저장 안 한 곡만 자동으로 다시 찾음
        self.assertIn("저장한 곡", page.items[0].reason)
        return page, page.items[0]

    def test_itunes_button_uses_runner_and_reports(self):
        from tests.test_itunes_service import FakeItunes
        settings_store.save(self.cfg, AppSettings(fill_dir=str(self.music), fill_auto_find=False))
        self.win.settings = settings_store.load(self.cfg)
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        fake = FakeItunes()
        page.itunes_runner = fake
        self.assertTrue(page.itunes_btn.enabled)
        with mock.patch("tunekeeper.ui.fill_page.messagebox.showinfo") as info:
            page.to_itunes()
            self.pump(lambda: info.called)
        self.assertEqual(len(fake.received), 2)
        self.assertIn("새로 추가 2곡", info.call_args[0][1])
        self.assertIn("[동기화]는 누르지 마세요", info.call_args[0][1])
        self.assertFalse(page.busy)

    def test_settings_toggles_saved(self):
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        page.lyrics_tg.toggle()
        page.keep_seg.select(1)
        page.on_keep_mine(1)
        s = settings_store.load(self.cfg)
        self.assertEqual((s.fill_lyrics, s.fill_keep_mine, s.fill_dir), (False, False, str(self.music)))

    def test_auto_find_off_and_backup_folder_waits_for_button(self):
        settings_store.save(self.cfg, AppSettings(fill_dir=str(self.music), fill_auto_find=False))
        self.win.settings = settings_store.load(self.cfg)
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        for _ in range(20):
            self.root.update()
        self.assertTrue(all(i.status is FillStatus.PENDING for i in page.items))

    def test_backup_folder_disables_rename(self):
        (self.music / ".tunekeeper").mkdir()
        self.win.on_mode(1)
        page = self.win.fill_page
        self.pump(lambda: page.target is not None and not page.busy)
        self.assertTrue(page.target.is_backup)
        for _ in range(20):
            self.root.update()
        self.assertTrue(all(i.status is FillStatus.PENDING for i in page.items))   # 백업 폴더는 자동 찾기 안 함
        self.assertFalse(page.rename_tg.enabled)
        self.assertIn("백업 폴더", page.folder_lbl.cget("text"))


if __name__ == "__main__":
    unittest.main()
