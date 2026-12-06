"""'정보 채우기' 화면. 인터넷 검색·저장·되돌리기는 작업 스레드에서 돌리고 결과는 큐로 받는다."""
from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from tunekeeper.app import fill_service, itunes_service, settings_service
from tunekeeper.app.fill_service import FillResult, FillService, FillTarget
from tunekeeper.domain.fill import FillStatus
from tunekeeper.ui import fill_model as fm
from tunekeeper.ui import widgets as w

log = logging.getLogger(__name__)

APP_TITLE = "TuneKeeper"
POLL_MS = 100
CHECK_SIZE = 20
WARN_FG = "#C45500"
COLUMNS = [("file", "파일", 250, "w", True), ("title", "곡명", 150, "w", True), ("artist", "아티스트", 120, "w", True),
           ("album", "앨범", 170, "w", True), ("year", "연도", 56, "w", False), ("lyr", "가사", 50, "center", False),
           ("status", "상태", 86, "w", False)]


class FillPage(tk.Frame):
    def __init__(self, parent, *, get_settings: Callable, set_settings: Callable, query: Callable[[], str],
                 service: FillService | None = None, undo_root: Path | None = None, itunes_runner=None):
        super().__init__(parent, bg=w.WHITE)
        self.f = w.fonts()
        self.get_settings, self.set_settings, self.query = get_settings, set_settings, query
        self.service = service or fill_service.make_service()
        self.undo_root = Path(undo_root) if undo_root else settings_service.undo_dir()
        self.itunes_runner = itunes_runner      # None이면 실제 아이튠즈(PowerShell)
        try:
            fill_service.purge_undo(self.undo_root)
        except OSError:
            log.warning("되돌리기 기록 정리 실패", exc_info=True)
        self.target: FillTarget | None = None
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.busy = False
        self.task = ""
        self.filter_index = 0
        self.last_result: FillResult | None = None
        self.dialog = None
        self._build()
        self.after(POLL_MS, self._poll)
        s = self.get_settings()
        if s.fill_dir and Path(s.fill_dir).is_dir():
            self.after(50, lambda: self.load_folder(Path(s.fill_dir)))
        else:
            self._show_empty("정보를 채울 폴더를 선택해 주세요",
                             "유튜브 등에서 받은 새 음원 폴더나 백업 폴더를 고르면\n"
                             "곡 정보·앨범 아트·가사를 찾아 채워 줍니다.", button=True)

    # ================================================================ 화면
    @property
    def settings(self):
        return self.get_settings()

    @property
    def keep_mine(self) -> bool:
        return self.settings.fill_keep_mine

    @property
    def want_lyrics(self) -> bool:
        return self.settings.fill_lyrics

    def _build(self) -> None:
        f, TB = self.f, w.TOOLBAR
        s = self.settings

        # ---- 설정 줄: 대상 폴더 [변경]  ○ 이름 바꾸기  ○ 가사 넣기 ........ 곡명·아티스트 [세그먼트]
        st = tk.Frame(self, bg=w.WHITE)
        st.pack(fill="x", padx=16, pady=10)
        tk.Label(st, text=w.ICONS["folder"], font=f["icon_s"], bg=w.WHITE, fg=w.BLUE).pack(side="left")
        tk.Label(st, text="대상", font=f["small"], bg=w.WHITE, fg=w.SUB).pack(side="left", padx=6)
        self.folder_lbl = tk.Label(st, text="선택해 주세요", font=f["body"], bg=w.WHITE, fg=w.BLUE)
        self.folder_lbl.pack(side="left")
        w.Tooltip(self.folder_lbl, lambda: str(self.target.folder) + (
            "\n백업 폴더: 빈 항목만 채우고 파일 이름은 바꾸지 않습니다" if self.target.is_backup else "")
            if self.target else "")
        self.folder_btn = w.RoundButton(st, "변경", width=56, height=26, font=f["small"], bg=w.WHITE,
                                        command=self.choose_folder)
        self.folder_btn.pack(side="left", padx=(8, 14))
        self.rename_tg = w.CheckToggle(st, "파일 이름 정리", s.fill_rename,
                                       command=lambda v: self.set_settings(fill_rename=v), bg=w.WHITE)
        self.rename_tg.pack(side="left", padx=(0, 12))
        w.Tooltip(self.rename_tg.label, lambda: "백업 폴더에서는 백업 기록과 어긋나지 않게 이름을 바꾸지 않습니다"
                  if self.target and self.target.is_backup
                  else "저장할 때 파일 이름을 '아티스트 - 곡명'으로 바꿉니다 (같은 폴더 안에서)")
        self.lyrics_tg = w.CheckToggle(st, "가사 넣기", s.fill_lyrics, command=self.on_lyrics_toggle, bg=w.WHITE)
        self.lyrics_tg.pack(side="left", padx=(0, 12))
        self.auto_tg = w.CheckToggle(st, "자동 찾기", s.fill_auto_find,
                                     command=lambda v: self.set_settings(fill_auto_find=v), bg=w.WHITE)
        self.auto_tg.pack(side="left")
        w.Tooltip(self.auto_tg.label, lambda: "새 음원 폴더를 열면 바로 정보를 찾습니다.\n"
                                              "백업 폴더는 곡이 많아 [정보 찾기]를 눌러야 시작합니다.")
        w.Tooltip(self.lyrics_tg.label, lambda: "LRCLIB(공개 가사 DB)에서 찾습니다.\n"
                                                "파일에 가사가 이미 있으면 그대로 둡니다.")
        seg = tk.Frame(st, bg=w.WHITE)
        seg.pack(side="right")
        tk.Label(seg, text="곡명·아티스트", font=f["small"], bg=w.WHITE, fg=w.SUB).pack(side="left", padx=(0, 6))
        self.keep_seg = w.Segmented(seg, ["내 값 유지", "검색 결과로"], selected=0 if s.fill_keep_mine else 1,
                                    bg=w.WHITE, command=self.on_keep_mine)
        self.keep_seg.pack(side="left")
        w.Tooltip(self.keep_seg, lambda: "내 값 유지: 곡명·아티스트는 파일 태그/파일명 그대로, 나머지만 검색 결과로\n"
                                         "검색 결과로: Apple 표기(영어일 수 있음)로 모두 맞춤")
        tk.Frame(self, bg=w.LINE, height=1).pack(fill="x")

        # ---- 상태 바
        bar = tk.Frame(self, bg=TB)
        bar.pack(side="bottom", fill="x")
        tk.Frame(self, bg=w.DIVIDER, height=1).pack(side="bottom", fill="x")
        sb = tk.Frame(bar, bg=TB)
        sb.pack(fill="x", padx=16, pady=10)
        self.summary_lbl = tk.Label(sb, text="", font=f["body"], bg=TB, fg=w.TEXT)
        self.summary_lbl.pack(side="left")
        btns = tk.Frame(sb, bg=TB)
        btns.pack(side="right")
        self.cancel_btn = w.RoundButton(btns, "취소", width=72, height=32, bg=TB, command=self.cancel)
        self.cancel_btn.set_enabled(False)
        self.cancel_btn.pack(side="left", padx=(0, 8))
        self.find_btn = w.RoundButton(btns, "정보 찾기", icon="search", width=110, height=32, bg=TB,
                                      command=self.find)
        self.find_btn.pack(side="left", padx=(0, 8))
        self.save_btn = w.RoundButton(btns, "저장", kind="primary", width=96, height=32, font=f["medium"], bg=TB,
                                      command=self.save)
        self.save_btn.pack(side="left")
        self.itunes_btn = w.RoundButton(btns, "아이튠즈에 넣기", width=130, height=32, bg=TB,
                                        command=self.to_itunes)
        self.itunes_btn.pack(side="left", padx=(8, 0))
        w.Tooltip(self.itunes_btn, lambda: "이 폴더의 곡을 PC 아이튠즈 보관함에 넣고 가사를 읽게 합니다.\n"
                                           "파일은 바꾸지 않고, 아이폰은 건드리지 않습니다.\n"
                                           "그다음 아이튠즈에서 아이폰으로 끌어다 넣으세요 (동기화 X).")
        self.activity = tk.Frame(sb, bg=TB)
        self.activity.pack(side="right", padx=20)
        self.progress = w.ThinProgress(self.activity, width=220, bg=TB)
        self.progress_lbl = tk.Label(self.activity, text="", font=f["small"], bg=TB, fg=w.SUB)
        self.result_row = tk.Frame(self.activity, bg=TB)
        self.result_lbl = tk.Label(self.result_row, text="", font=f["small"], bg=TB, fg=w.SUB)
        self.result_lbl.pack(side="left")
        w.RoundButton(self.result_row, "결과 보기", kind="plain", height=26, font=f["small"], bg=TB,
                      command=lambda: self.last_result and FillResultDialog(self, self.last_result)
                      ).pack(side="left", padx=(4, 0))

        # ---- 필터 줄
        fl = tk.Frame(self, bg=w.WHITE)
        fl.pack(fill="x", padx=16, pady=(10, 4))
        self.filter_seg = w.Segmented(fl, [n for n, _ in fm.FILL_FILTERS], bg=w.WHITE, command=self.on_filter)
        self.filter_seg.pack(side="left")
        self.review_btn = w.RoundButton(fl, "확인 필요 곡 검토", kind="plain", width=176, height=30, bg=w.WHITE,
                                        command=self.review)
        self.review_btn.pack(side="left", padx=12)
        self.undo_btn = w.RoundButton(fl, "되돌리기…", kind="plain", height=28, font=f["small"], bg=w.WHITE,
                                      command=self.undo_menu)
        self.undo_btn.pack(side="right")
        info = tk.Label(fl, text="Apple 음악 검색(미국)·LRCLIB 사용 · 검색어만 전송 ⓘ", font=f["small"],
                        bg=w.WHITE, fg=w.SUB)
        info.pack(side="right", padx=8)
        w.Tooltip(info, lambda: "[정보 찾기]를 누를 때만 곡명·아티스트 검색어를 보냅니다.\n"
                                "한국 스토어는 음원을 팔지 않아 미국 스토어에서 찾습니다.\n"
                                "더블클릭(또는 Enter)하면 곡별로 자세히 볼 수 있습니다.")

        # ---- 목록 / 빈 화면
        self.body = tk.Frame(self, bg=w.WHITE)
        self.body.pack(fill="both", expand=True)
        self.list_frame = tk.Frame(self.body, bg=w.WHITE)
        self.tree = ttk.Treeview(self.list_frame, columns=[c[0] for c in COLUMNS], show="tree headings",
                                 style="Apple.Treeview", selectmode="extended")
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=46, minwidth=46, stretch=False, anchor="center")
        for key, text, width, anchor, stretch in COLUMNS:
            self.tree.heading(key, text=text, anchor="w" if anchor == "w" else "center")
            self.tree.column(key, width=width, anchor=anchor, stretch=stretch)
        self.tree.tag_configure("warn", foreground=WARN_FG)
        self.tree.tag_configure("muted", foreground=w.MUTED)
        scroll = ttk.Scrollbar(self.list_frame, orient="vertical", command=self.tree.yview,
                               style="Thin.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y", padx=(0, 4))
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<Double-1>", self.on_double)
        self.tree.bind("<Return>", lambda e: self.open_selected())
        self.tree.bind("<space>", self.on_space)
        self.tree.bind("<Button-3>", self.on_tree_menu)

        self.empty = tk.Frame(self.body, bg=w.WHITE)
        inner = tk.Frame(self.empty, bg=w.WHITE)
        inner.place(relx=.5, rely=.42, anchor="center")
        tk.Label(inner, text=w.ICONS["music"], font=f["icon_xl"], bg=w.WHITE, fg=w.MUTED).pack()
        self.empty_title = tk.Label(inner, text="", font=f["big"], bg=w.WHITE, fg=w.TEXT)
        self.empty_title.pack(pady=(10, 2))
        self.empty_msg = tk.Label(inner, text="", font=f["body"], bg=w.WHITE, fg=w.SUB, justify="center")
        self.empty_msg.pack()
        self.empty_btn = w.RoundButton(inner, "폴더 선택", width=110, height=32, bg=w.WHITE,
                                       command=self.choose_folder)
        self._sync_controls()

    def _show_empty(self, title: str, msg: str, button: bool) -> None:
        self.list_frame.pack_forget()
        self.empty_title.configure(text=title)
        self.empty_msg.configure(text=msg)
        if button:
            self.empty_btn.pack(pady=(16, 0))
        else:
            self.empty_btn.pack_forget()
        self.empty.pack(fill="both", expand=True)

    def _show_list(self) -> None:
        self.empty.pack_forget()
        self.list_frame.pack(fill="both", expand=True)

    def _show_activity(self, mode: str | None) -> None:
        for c in (self.progress, self.progress_lbl, self.result_row):
            c.pack_forget()
        if mode == "progress":
            self.progress.pack(anchor="w")
            self.progress_lbl.pack(anchor="w")
        elif mode == "result":
            self.result_row.pack(anchor="w")

    def _sync_controls(self) -> None:
        busy, has = self.busy, bool(self.target and self.target.items)
        self.folder_btn.set_enabled(not busy)
        self.find_btn.set_enabled(not busy and has)
        self.save_btn.set_enabled(not busy and has)
        self.itunes_btn.set_enabled(not busy and has)
        self.cancel_btn.set_enabled(busy and self.task in ("find", "save", "itunes"))
        self.undo_btn.set_enabled(not busy)
        self.keep_seg.set_enabled(not busy)
        self.lyrics_tg.set_enabled(not busy)
        self.auto_tg.set_enabled(not busy)
        self.rename_tg.set_enabled(not busy and not (self.target and self.target.is_backup))
        n_review = sum(i.status is FillStatus.REVIEW for i in self.items)
        self.review_btn.text = f"확인 필요 곡 검토 ({n_review})" if n_review else "확인 필요 곡 검토"
        self.review_btn.set_enabled(not busy and n_review > 0)

    # ================================================================ 목록
    @property
    def items(self):
        return self.target.items if self.target else []

    def shown(self) -> list[int]:
        return fm.visible(self.items, self.query(), fm.FILL_FILTERS[self.filter_index][1])

    def render(self) -> None:
        if not self.target:
            return
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for idx in self.shown():
            it = self.items[idx]
            tag = "warn" if it.status in fm.WARN else ("muted" if it.status is FillStatus.SAVED else "")
            self.tree.insert("", "end", iid=str(idx), image=w.Images.circle(CHECK_SIZE, fm.check_kind(it)),
                             values=fm.row_values(self.target, it, self.want_lyrics), tags=(tag,))
        keep = [i for i in sel if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self.filter_seg.set_options(fm.filter_labels(self.items))
        self.update_summary()

    def refresh_row(self, idx: int) -> None:
        if self.target and self.tree.exists(str(idx)):
            it = self.items[idx]
            tag = "warn" if it.status in fm.WARN else ("muted" if it.status is FillStatus.SAVED else "")
            self.tree.item(str(idx), image=w.Images.circle(CHECK_SIZE, fm.check_kind(it)),
                           values=fm.row_values(self.target, it, self.want_lyrics), tags=(tag,))
        self.filter_seg.set_options(fm.filter_labels(self.items))
        self.update_summary()

    def update_summary(self) -> None:
        self.summary_lbl.configure(text=fm.summary(self.items))
        self._sync_controls()

    def on_filter(self, index: int) -> None:
        self.filter_index = index
        self.render()

    def _toggle(self, idxs: list[int]) -> None:
        for idx in idxs:
            it = self.items[idx]
            if it.status in fm.CHECKABLE:
                it.checked = not it.checked
                self.refresh_row(idx)

    def on_tree_click(self, event):
        if self.tree.identify_region(event.x, event.y) == "heading":
            return None
        row, col = self.tree.identify_row(event.y), self.tree.identify_column(event.x)
        if row and col == "#0":
            if not self.busy:
                self._toggle([int(row)])
            return "break"
        return None

    def on_space(self, _e) -> str:
        if not self.busy:
            self._toggle([int(i) for i in self.tree.selection()])
        return "break"

    def on_double(self, event):
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_column(event.x) != "#0":
            self.open_dialog(self.shown(), int(row))
            return "break"
        return None

    def open_selected(self) -> None:
        sel = self.tree.selection()
        if sel:
            self.open_dialog(self.shown(), int(sel[0]))

    def review(self) -> None:
        order = fm.review_order(self.items, self.shown())
        if order:
            self.open_dialog(order, order[0])

    def open_dialog(self, order: list[int], start: int) -> None:
        if self.busy or not self.target:
            return
        from tunekeeper.ui.fill_dialog import FillDialog
        self.dialog = FillDialog(self, order, start)

    # ================================================================ 설정
    def choose_folder(self) -> None:
        if self.busy:
            return
        path = filedialog.askdirectory(title="정보를 채울 폴더 선택", initialdir=self.settings.fill_dir or None)
        if path:
            self.set_settings(fill_dir=str(Path(path)))
            self.load_folder(Path(path))

    def load_folder(self, folder: Path) -> None:
        self.folder_lbl.configure(text=w.elide_middle(str(folder), self.f["body"], 190), fg=w.TEXT)
        self._show_empty("폴더를 읽는 중…", "", button=False)
        backup_dir = self.settings.backup_dir
        undo_root = self.undo_root
        self.run_task("scan", lambda: fill_service.scan_folder(folder, backup_dir, undo_root), self._on_scanned)

    def _on_scanned(self, target: FillTarget) -> None:
        self.target = target
        name = w.elide_middle(str(target.folder), self.f["body"], 190)
        self.folder_lbl.configure(text=name + ("  · 백업 폴더" if target.is_backup else ""), fg=w.TEXT)
        self.rename_tg.set(self.settings.fill_rename and not target.is_backup)
        if not target.items:
            self._show_empty("MP3 파일이 없습니다", "하위 폴더까지 찾아봤지만 MP3 파일이 없습니다.", button=True)
        else:
            self._show_list()
        self._show_activity(None)
        self.render()
        if (target.items and not target.is_backup and self.settings.fill_auto_find
                and any(i.status is FillStatus.PENDING for i in target.items)):
            self.after(100, self.find)

    def on_keep_mine(self, index: int) -> None:
        self.set_settings(fill_keep_mine=index == 0)
        for it in self.items:
            if it.status in (FillStatus.AUTO, FillStatus.REVIEW, FillStatus.NOT_FOUND):
                self.service.recompose(it, self.keep_mine)
        self.render()

    def on_lyrics_toggle(self, value: bool) -> None:
        self.set_settings(fill_lyrics=value)
        self.render()

    # ================================================================ 작업 (스레드)
    def run_task(self, kind: str, fn: Callable, on_done: Callable, on_error: Callable | None = None) -> bool:
        if self.busy:
            return False
        self.busy, self.task = True, kind
        self.service.cancel.clear()
        self._sync_controls()

        def work():
            try:
                self.events.put(("done", (on_done, fn())))
            except Exception as e:      # noqa: BLE001 — 화면에 알린다
                log.exception("작업 실패: %s", kind)
                self.events.put(("error", (on_error, e)))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        return True

    def run_light(self, fn: Callable, on_done: Callable) -> None:
        """미리보기 이미지처럼 목록을 막지 않는 짧은 작업."""
        def work():
            try:
                self.events.put(("light", (on_done, fn())))
            except Exception:           # noqa: BLE001
                log.debug("미리보기 작업 실패", exc_info=True)
        threading.Thread(target=work, daemon=True).start()

    def _poll(self) -> None:
        last_progress = None
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "progress":
                    last_progress = payload
                elif kind == "light":
                    cb, result = payload
                    cb(result)
                else:
                    last_progress = None
                    self.busy, self.task = False, ""
                    cb, value = payload
                    if kind == "done":
                        cb(value)
                    else:
                        self._show_activity(None)
                        if cb:
                            cb(value)
                        else:
                            messagebox.showerror(APP_TITLE, f"작업에 실패했습니다: {value}", parent=self)
                    self._sync_controls()
        except queue.Empty:
            pass
        except tk.TclError:
            log.debug("화면이 닫힌 뒤의 이벤트", exc_info=True)
        if last_progress and self.busy:
            n, total, name, verb = last_progress
            self.progress.set(n / max(total, 1))
            self.progress_lbl.configure(text=f"{verb} {n}/{total} · {w.elide_middle(name, self.f['small'], 170)}")
        try:
            self.after(POLL_MS, self._poll)
        except tk.TclError:
            pass

    def cancel(self) -> None:
        self.service.cancel.set()
        self.progress_lbl.configure(text="멈추는 중… (지금 곡까지 끝내고 멈춥니다)")
        self.cancel_btn.set_enabled(False)

    # ================================================================ 찾기 / 저장 / 되돌리기
    def find(self) -> None:
        if not self.target or self.busy:
            return
        todo = [i for i in self.items if i.status in (FillStatus.PENDING, FillStatus.ERROR, FillStatus.NOT_FOUND)]
        again = False
        if not todo:
            n_saved = sum(i.status is FillStatus.SAVED for i in self.items)
            msg = "새로 찾을 곡이 없습니다.\n"
            msg += (f"저장한 곡 {n_saved}곡도 포함해 확정하지 않은 곡을 다시 찾을까요?" if n_saved
                    else "확정하지 않은 곡을 다시 찾을까요?")
            if not messagebox.askyesno(APP_TITLE, msg, parent=self):
                return
            todo = [i for i in self.items if i.status is not FillStatus.CONFIRMED]
            again = True
        if not todo:
            return
        keep, lyr = self.keep_mine, self.want_lyrics
        self._show_activity("progress")
        self.progress.set(0)
        self.progress_lbl.configure(text="검색 준비 중…")

        def work():
            return self.service.find_all(
                todo, keep, lyr, on_progress=lambda n, t, it: self.events.put(("progress", (n, t, it.name, "검색"))),
                include_saved=again)

        self.run_task("find", work, self._on_found)

    def _on_found(self, finished: bool) -> None:
        self._show_activity("result")
        n_auto = sum(i.status is FillStatus.AUTO for i in self.items)
        n_rev = sum(i.status is FillStatus.REVIEW for i in self.items)
        n_err = sum(i.status is FillStatus.ERROR for i in self.items)
        text = ("검색 완료" if finished else "검색 멈춤") + f" · 자동 {n_auto} · 확인 필요 {n_rev}"
        if n_err:
            text += f" · 오류 {n_err}"
        self.result_lbl.configure(text=text, fg=w.DANGER if n_err else w.SUB)
        self.render()

    def save(self) -> None:
        if not self.target or self.busy:
            return
        todo = [i for i in self.items if i.checked and i.status in fm.CHECKABLE]
        if not todo:
            messagebox.showinfo(APP_TITLE, "저장할 곡을 선택해 주세요.\n(먼저 [정보 찾기]를 눌러야 합니다)", parent=self)
            return
        n_rev = sum(i.status is FillStatus.REVIEW for i in todo)
        rename = self.settings.fill_rename and not self.target.is_backup
        msg = f"{len(todo)}곡에 정보를 저장합니다."
        if n_rev:
            msg += f"\n(이 중 {n_rev}곡은 아직 확인하지 않은 곡입니다)"
        if self.target.is_backup:
            msg += "\n\n백업 폴더라서 빈 항목만 채우고 파일 이름은 바꾸지 않습니다. 앨범 아트는 새로 바꿉니다."
        elif rename:
            msg += "\n파일 이름을 '아티스트 - 곡명'으로 바꿉니다."
        msg += "\n\n원래 정보는 되돌리기 기록에 보관됩니다. 저장할까요?"
        if not messagebox.askyesno(APP_TITLE, msg, parent=self):
            return
        target, lyr = self.target, self.want_lyrics
        self._show_activity("progress")
        self.progress.set(0)
        self.progress_lbl.configure(text="저장 준비 중…")

        def work():
            return self.service.save(target, todo, self.undo_root, rename=rename, want_lyrics=lyr,
                                     on_progress=lambda n, t, it: self.events.put(("progress", (n, t, it.name, "저장"))))

        self.run_task("save", work, self._on_saved)

    def _on_saved(self, result: FillResult) -> None:
        self.last_result = result
        text = f"저장 {len(result.saved)}곡" + (f" · 실패 {len(result.failed)}곡" if result.failed else "")
        if result.cancelled:
            text += " · 멈춤"
        self.result_lbl.configure(text=text, fg=w.DANGER if result.failed else w.SUB)
        self._show_activity("result")
        self.render()
        FillResultDialog(self, result)

    def to_itunes(self) -> None:
        if not self.target or self.busy or not self.items:
            return
        folder = self.target.folder
        msg = (f"이 폴더의 곡 {len(self.items)}개를 PC 아이튠즈 보관함에 넣고 가사를 읽게 합니다.\n"
               "이미 보관함에 있는 곡은 가사만 다시 읽습니다.\n\n"
               "파일은 바꾸지 않고, 아이폰은 건드리지 않습니다.\n"
               "아이튠즈가 꺼져 있으면 자동으로 켜집니다. 진행할까요?")
        if not messagebox.askyesno(APP_TITLE, msg, parent=self):
            return
        self._show_activity("progress")
        self.progress.set(0)
        self.progress_lbl.configure(text="아이튠즈 여는 중…")
        cancel, runner = self.service.cancel, self.itunes_runner

        def work():
            return itunes_service.add_to_itunes(
                folder, runner, cancel=cancel,
                on_progress=lambda n, t, name: self.events.put(("progress", (n, t, name, "아이튠즈"))))

        self.run_task("itunes", work, self._on_itunes)

    def _on_itunes(self, r: itunes_service.ItunesResult) -> None:
        text = f"아이튠즈 {r.done}곡" + (f" · 실패 {len(r.failed)}곡" if r.failed else "")
        if r.cancelled:
            text += " · 멈춤"
        self.result_lbl.configure(text=text, fg=w.DANGER if r.failed else w.SUB)
        self._show_activity("result")
        msg = (f"새로 추가 {r.added}곡 · 이미 있음 {r.existing}곡 · 가사 있음 {r.with_lyrics}곡"
               + (f" · 실패 {len(r.failed)}곡" if r.failed else "") + (" · 중간에 멈춤" if r.cancelled else ""))
        if r.failed:
            msg += "\n\n실패한 곡:\n" + "\n".join(f"{n}: {e}" for n, e in r.failed[:15])
        msg += ("\n\n이제 아이튠즈에서 곡을 아이폰으로 끌어다 넣으세요.\n"
                "아이폰에 이미 있는 곡은 아이폰에서 지운 뒤 넣어야 가사가 함께 들어갑니다.\n"
                "[동기화]는 누르지 마세요 (아이폰에만 있는 곡이 지워질 수 있습니다).")
        (messagebox.showwarning if r.failed else messagebox.showinfo)(APP_TITLE, msg, parent=self)

    def undo_menu(self) -> None:
        records = fill_service.undo_records(self.undo_root)[:15]
        menu = tk.Menu(self, tearoff=False, font=self.f["body"])
        if not records:
            menu.add_command(label="되돌릴 기록이 없습니다", state="disabled")
        for rec in records:
            left, total = fill_service.record_remaining(rec)
            if left == 0:
                menu.add_command(label=f"{_record_label(rec)} · {total}곡 · 모두 되돌림", state="disabled")
            else:
                more = f" (남은 곡 {left})" if left < total else ""
                menu.add_command(label=f"{_record_label(rec)} · {total}곡 저장{more}…",
                                 command=lambda r=rec: UndoPickDialog(self, r))
        b = self.undo_btn
        menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2)

    def _later_ok(self, pairs: list[tuple[Path, list[int]]]) -> bool:
        """고른 곡을 그 뒤에 또 저장했으면 확인을 받는다."""
        later: dict[str, list[Path]] = {}
        for record, idxs in pairs:
            later.update(fill_service.later_saves(self.undo_root, record, idxs))
        if not later:
            return True
        lines = [f"· {name} → {', '.join(_record_label(r) for r in recs)}에 다시 저장" for name, recs in later.items()]
        return messagebox.askyesno(APP_TITLE, "이 곡은 그 뒤에 다시 저장했습니다:\n" + "\n".join(lines[:10])
                                   + "\n\n되돌리면 그 뒤에 저장한 변경도 사라집니다. 계속할까요?",
                                   icon="warning", parent=self)

    def undo(self, record: Path, indexes: list[int] | None = None) -> None:
        """기록 하나를 되돌린다 (indexes 가 없으면 남은 곡 전부)."""
        if self.busy:
            return
        if indexes is None:
            n = fill_service.record_remaining(record)[0]
            idxs = [i for i, e in enumerate(fill_service.record_entries(record)) if not e.restored]
            if not messagebox.askyesno(APP_TITLE, f"{_record_label(record)}에 저장한 {n}곡을 원래 정보와 "
                                                  "이름으로 되돌릴까요?", parent=self):
                return
        else:
            idxs = indexes
        if not self._later_ok([(record, idxs)]):
            return
        self.run_task("undo", lambda: fill_service.undo_selected(record, indexes), self._on_undone)

    def undo_items(self, items: list) -> None:
        """목록에서 고른 '저장됨' 곡만 저장 전으로."""
        items = [i for i in items if i.status is FillStatus.SAVED and i.undo_ref is not None]
        if self.busy or not items:
            return
        name = items[0].name if len(items) == 1 else f"{len(items)}곡"
        if not messagebox.askyesno(APP_TITLE, f"{name}을(를) 저장 전 정보·앨범 아트·가사·파일 이름으로 "
                                              "되돌릴까요?", parent=self):
            return
        pairs: dict[Path, list[int]] = {}
        for it in items:
            pairs.setdefault(it.undo_ref[0], []).append(it.undo_ref[1])
        if not self._later_ok(list(pairs.items())):
            return
        self.run_task("undo", lambda: fill_service.undo_items(items), self._on_undone)

    def _on_undone(self, outcome: fill_service.UndoOutcome) -> None:
        msg = f"{outcome.done}곡을 되돌렸습니다."
        if outcome.errors:
            msg += "\n\n되돌리지 못한 곡:\n" + "\n".join(outcome.errors[:15])
        if outcome.done:
            msg += ("\n\n파일만 되돌렸습니다. 아이튠즈나 아이폰에 이미 넣은 곡이면\n"
                    "다시 넣어야 반영됩니다.")
        (messagebox.showwarning if outcome.errors else messagebox.showinfo)(APP_TITLE, msg, parent=self)
        self._reload_restored(outcome.restored)

    def _reload_restored(self, restored: list[tuple[str, str]]) -> None:
        """되돌린 곡만 다시 읽는다. 다른 곡의 확정·수정 내용은 그대로 둔다."""
        if not self.target or not restored:
            return
        import os
        key = lambda p: os.path.normcase(os.path.abspath(str(p)))   # noqa: E731
        back = {key(cur): orig for cur, orig in restored}
        for i, it in enumerate(self.items):
            orig = back.get(key(it.path))
            if orig is not None and Path(orig).exists():
                self.items[i] = fill_service.read_item(Path(orig))
        self.render()

    def on_tree_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row or self.busy:
            return None
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        sel = [self.items[int(i)] for i in self.tree.selection()]
        saved = [i for i in sel if i.status is FillStatus.SAVED and i.undo_ref is not None]
        menu = tk.Menu(self, tearoff=False, font=self.f["body"])
        menu.add_command(label="자세히 보기", command=lambda: self.open_dialog(self.shown(), int(row)))
        menu.add_separator()
        if saved:
            label = "이 곡 저장 전으로 되돌리기" if len(saved) == 1 else f"선택한 {len(saved)}곡 저장 전으로 되돌리기"
            menu.add_command(label=label, command=lambda: self.undo_items(saved))
        else:
            menu.add_command(label="저장 전으로 되돌리기 (이번에 저장한 곡만)", state="disabled")
        menu.tk_popup(event.x_root, event.y_root)
        return "break"


def _record_label(folder: Path) -> str:
    name = folder.name   # YYYY-MM-DD_HHMMSS
    try:
        d, t = name.split("_")[:2]
        return f"{d[5:7]}/{d[8:10]} {t[:2]}:{t[2:4]}"
    except (ValueError, IndexError):
        return name


class UndoPickDialog:
    """저장 기록 하나의 곡 목록. 체크한 곡만 되돌린다 (이미 되돌린 곡은 회색·고를 수 없음)."""

    def __init__(self, page: FillPage, record: Path):
        self.page, self.record = page, record
        f = w.fonts()
        self.entries = fill_service.record_entries(record)
        self.checked = {i for i, e in enumerate(self.entries) if not e.restored}
        win = self.win = tk.Toplevel(page, bg=w.WHITE)
        win.title("되돌릴 곡 고르기")
        win.transient(page.winfo_toplevel())
        win.geometry("640x460")
        frame = tk.Frame(win, bg=w.WHITE)
        frame.pack(fill="both", expand=True, padx=20, pady=16)
        tk.Label(frame, text=f"{_record_label(record)}에 저장한 곡", font=f["big"], bg=w.WHITE,
                 fg=w.TEXT).pack(anchor="w")
        tk.Label(frame, text="체크한 곡만 저장 전 정보·앨범 아트·가사·파일 이름으로 되돌립니다.", font=f["small"],
                 bg=w.WHITE, fg=w.SUB).pack(anchor="w", pady=(2, 10))
        btns = tk.Frame(frame, bg=w.WHITE)
        btns.pack(side="bottom", fill="x", pady=(12, 0))
        box = tk.Frame(frame, bg=w.WHITE, highlightthickness=1, highlightbackground=w.LINE)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("name", "state"), show="tree headings", style="Apple.Treeview",
                                 selectmode="browse")
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=46, minwidth=46, stretch=False, anchor="center")
        self.tree.heading("name", text="파일", anchor="w")
        self.tree.column("name", width=440, anchor="w")
        self.tree.heading("state", text="상태", anchor="w")
        self.tree.column("state", width=80, anchor="w", stretch=False)
        self.tree.tag_configure("muted", foreground=w.MUTED)
        sc = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview, style="Thin.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=sc.set)
        sc.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Button-1>", self.on_click)
        self.tree.bind("<space>", lambda e: (self.toggle(self.tree.focus()), "break")[1])
        self.all_btn = w.RoundButton(btns, "모두 선택/해제", kind="plain", height=30, bg=w.WHITE,
                                     command=self.toggle_all)
        self.all_btn.pack(side="left")
        w.RoundButton(btns, "취소", width=72, height=32, bg=w.WHITE, command=win.destroy).pack(side="right")
        self.go_btn = w.RoundButton(btns, "선택한 곡 되돌리기", kind="primary", width=150, height=32, bg=w.WHITE,
                                    command=self.run)
        self.go_btn.pack(side="right", padx=8)
        self.render()
        win.bind("<Escape>", lambda e: win.destroy())
        win.update_idletasks()
        top = page.winfo_toplevel()
        x = top.winfo_rootx() + (top.winfo_width() - win.winfo_width()) // 2
        y = top.winfo_rooty() + (top.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()

    @staticmethod
    def _name(e) -> str:
        cur, orig = Path(e.current).name, Path(e.original).name
        return orig if e.restored or cur == orig else f"{orig} ← {cur}"

    def render(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for i, e in enumerate(self.entries):
            kind = "na" if e.restored else ("on" if i in self.checked else "off")
            self.tree.insert("", "end", iid=str(i), image=w.Images.circle(CHECK_SIZE, kind),
                             values=(self._name(e), "되돌림" if e.restored else "저장됨"),
                             tags=("muted",) if e.restored else ())
        n = len(self.checked)
        self.go_btn.text = f"선택한 {n}곡 되돌리기" if n else "선택한 곡 되돌리기"
        self.go_btn.set_enabled(n > 0)

    def toggle(self, iid: str) -> None:
        if not iid:
            return
        i = int(iid)
        if self.entries[i].restored:
            return
        self.checked ^= {i}
        self.render()

    def toggle_all(self) -> None:
        avail = {i for i, e in enumerate(self.entries) if not e.restored}
        self.checked = set() if self.checked == avail else avail
        self.render()

    def on_click(self, event):
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_region(event.x, event.y) != "heading":
            self.toggle(row)
            return "break"
        return None

    def run(self) -> None:
        idxs = sorted(self.checked)
        if not idxs:
            return
        self.win.grab_release()
        self.win.destroy()
        self.page.undo(self.record, idxs)


class FillResultDialog:
    def __init__(self, page: FillPage, result: FillResult):
        f = w.fonts()
        win = tk.Toplevel(page, bg=w.WHITE)
        win.title("정보 저장 결과")
        win.transient(page.winfo_toplevel())
        win.geometry("560x460")
        frame = tk.Frame(win, bg=w.WHITE)
        frame.pack(fill="both", expand=True, padx=24, pady=20)
        head = "정보를 저장했습니다" if not result.failed else "일부 곡을 저장하지 못했습니다"
        tk.Label(frame, text=head, font=f["big"], bg=w.WHITE, fg=w.TEXT).pack(anchor="w")
        tk.Label(frame, text=f"저장 {len(result.saved)}곡 · 실패 {len(result.failed)}곡"
                 + (" · 중간에 멈춤" if result.cancelled else ""), font=f["body"], bg=w.WHITE,
                 fg=w.DANGER if result.failed else w.SUB).pack(anchor="w", pady=(2, 10))
        btns = tk.Frame(frame, bg=w.WHITE)
        btns.pack(side="bottom", fill="x", pady=(14, 0))
        box = tk.Frame(frame, bg=w.WHITE, highlightthickness=1, highlightbackground=w.LINE)
        box.pack(fill="both", expand=True)
        txt = tk.Text(box, font=f["small"], bd=0, relief="flat", bg="#FAFAFC", fg=w.TEXT, wrap="word",
                      padx=10, pady=8)
        sc = ttk.Scrollbar(box, orient="vertical", command=txt.yview, style="Thin.Vertical.TScrollbar")
        txt.configure(yscrollcommand=sc.set)
        sc.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.tag_configure("name", font=f["medium"])
        txt.tag_configure("fail", foreground=w.DANGER)
        for name, msg in result.failed:
            txt.insert("end", f"✗ {name}\n", ("name", "fail"))
            txt.insert("end", f"   {msg}\n\n", "fail")
        for name, changes in result.saved:
            txt.insert("end", f"{name}\n", "name")
            for c in changes or []:
                txt.insert("end", f"   {c}\n")
            if not changes:
                txt.insert("end", "   바뀐 내용 없음\n")
            txt.insert("end", "\n")
        txt.configure(state="disabled")

        def do_undo():
            win.destroy()
            if result.undo_folder:
                page.undo(result.undo_folder)

        if result.undo_folder and result.saved:
            w.RoundButton(btns, "되돌리기", width=96, height=32, bg=w.WHITE, command=do_undo).pack(side="left")
        if page.target:
            w.RoundButton(btns, "폴더 열기", width=96, height=32, bg=w.WHITE,
                          command=lambda: _open(page.target.folder)).pack(side="left", padx=8)
        w.RoundButton(btns, "닫기", kind="primary", width=80, height=32, bg=w.WHITE,
                      command=win.destroy).pack(side="right")
        win.bind("<Escape>", lambda e: win.destroy())
        win.update_idletasks()
        top = page.winfo_toplevel()
        x = top.winfo_rootx() + (top.winfo_width() - win.winfo_width()) // 2
        y = top.winfo_rooty() + (top.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()
        self.win = win


def _open(path) -> None:
    import os
    try:
        os.startfile(str(path))     # noqa: S606
    except OSError as e:
        messagebox.showerror(APP_TITLE, f"열 수 없습니다: {e}")
