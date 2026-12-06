"""메인 창 (화면 계층, 툴바형). app, domain 계층만 참조한다.

기기 연결과 백업은 작업 스레드에서 돌리고, 결과는 큐로 받아 100ms 마다 화면에 반영한다.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from tunekeeper.app import settings_service
from tunekeeper.app.backup_service import (BackupOptions, backup_from_device, default_selection,
                                           free_space, plan_statuses)
from tunekeeper.app.library_service import LibraryScan, scan_device
from tunekeeper.domain.backup import BackupProgress, BackupResult, Outcome, PlanStatus
from tunekeeper.domain.errors import MuError
from tunekeeper.domain.tags import TagMode
from tunekeeper.ui import widgets as w
from tunekeeper.ui.list_model import (FILTERS, filter_labels, human_size, selection_summary, size_text,
                                      sort_tracks, visible_tracks)

APP_TITLE = "TuneKeeper"
POLL_MS = 100
CHECK_SIZE = 20
TAG_MODES = [TagMode.UNIFY, TagMode.FILL_EMPTY]
TAG_MODE_LABELS = ["DB 기준 통일", "빈 항목만"]
COLUMNS = [("title", "곡명", 250, "w", True), ("artist", "아티스트", 190, "w", True),
           ("album", "앨범", 190, "w", True), ("status", "상태", 96, "w", False), ("size", "크기", 80, "e", False)]

log = logging.getLogger(__name__)


class MainWindow:
    def __init__(self, root: tk.Tk, icon_dir: Path | None = None, fill_page_factory=None):
        self.root = root
        self.fill_page_factory = fill_page_factory      # 테스트에서 가짜 검색 서비스를 넣을 때
        self.fill_page = None
        self.mode = 0                                   # 0: 백업, 1: 정보 채우기
        self.icon_dir = Path(icon_dir) if icon_dir else None
        self.f = w.fonts()
        self.settings = settings_service.load_settings()
        self.scan: LibraryScan | None = None
        self.statuses: dict[int, PlanStatus] = {}
        self.checked: set[int] = set()
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.cancel_event: threading.Event | None = None
        self.last_result: BackupResult | None = None
        self.closing = False
        self._busy = False
        self._backing_up = False
        self.filter_index = 0
        self.sort_key: str | None = None
        self.sort_desc = False

        root.title(APP_TITLE)
        root.geometry("1040x700")
        root.minsize(940, 520)
        root.configure(bg=w.WHITE)
        self._build()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Control-f>", lambda e: self.search.focus())
        root.after(POLL_MS, self._poll)
        root.after(200, self.refresh_device)

    # ================================================================ 화면 구성
    def _build(self) -> None:
        f, r = self.f, self.root
        TB = w.TOOLBAR

        # ---- 툴바: 앱 이름 | 기기 ⟳ ............ 필터  검색
        tb = tk.Frame(r, bg=TB)
        tb.pack(fill="x")
        t = tk.Frame(tb, bg=TB)
        t.pack(fill="x", padx=16, pady=10)
        self._app_logo(t, TB).pack(side="left")
        tk.Label(t, text=APP_TITLE, font=f["title"], bg=TB, fg=w.TEXT).pack(side="left", padx=(8, 16))
        self.mode_seg = w.Segmented(t, ["백업", "정보 채우기"], bg=TB, command=self.on_mode)
        self.mode_seg.pack(side="left", padx=(0, 14))
        self.device_group = dg = tk.Frame(t, bg=TB)
        dg.pack(side="left")
        tk.Frame(dg, bg=w.DIVIDER, width=1, height=22).pack(side="left", padx=(0, 14))
        tk.Label(dg, text=w.ICONS["phone"], font=f["icon"], bg=TB, fg=w.SUB).pack(side="left")
        self.device_name = tk.Label(dg, text="기기 확인 중…", font=f["medium"], bg=TB, fg=w.TEXT)
        self.device_name.pack(side="left", padx=(6, 4))
        self.device_sub = tk.Label(dg, text="", font=f["small"], bg=TB, fg=w.SUB)
        self.device_sub.pack(side="left")
        self.refresh_btn = w.RoundButton(dg, icon="refresh", width=30, height=30, kind="plain", bg=TB,
                                         command=self.refresh_device)
        self.refresh_btn.pack(side="left", padx=6)
        w.Tooltip(self.refresh_btn, lambda: "기기 다시 읽기")
        self.search = w.SearchBox(t, width=220, bg=TB, on_change=lambda q: self.on_search())
        self.search.pack(side="right")
        w.Tooltip(self.search, lambda: ("파일명·" if self.mode else "") + "곡명·아티스트·앨범 검색 (Ctrl+F, Esc로 지우기)")
        tk.Frame(r, bg=w.DIVIDER, height=1).pack(fill="x")

        # 백업 화면 (정보 채우기 화면과 번갈아 보임)
        self.backup_page = r = tk.Frame(r, bg=w.WHITE)
        r.pack(fill="both", expand=True)

        # ---- 설정 줄: 백업 폴더 [변경]  기록 폴더 [변경]  ........  태그 [세그먼트]
        st = tk.Frame(r, bg=w.WHITE)
        st.pack(fill="x", padx=16, pady=10)
        self.backup_path_lbl, self.backup_dir_btn = self._path_item(st, "백업", self.choose_backup_dir,
                                                                    lambda: self.settings.backup_dir)
        self.record_path_lbl, self.record_dir_btn = self._path_item(st, "기록", self.record_menu,
                                                                    self._record_dir_text, pad=(22, 0))
        seg = tk.Frame(st, bg=w.WHITE)
        seg.pack(side="right")
        tk.Label(seg, text="태그", font=f["small"], bg=w.WHITE, fg=w.SUB).pack(side="left", padx=(0, 8))
        self.tag_seg = w.Segmented(seg, TAG_MODE_LABELS, selected=TAG_MODES.index(self.settings.tag_mode),
                                   bg=w.WHITE, command=self.on_tag_mode)
        self.tag_seg.pack(side="left")
        w.Tooltip(self.tag_seg, lambda: "DB 기준 통일: 곡 정보를 아이폰 기준으로 맞춤\n"
                                        "빈 항목만: 파일에 없는 정보만 채움")
        self._update_paths()
        tk.Frame(r, bg=w.LINE, height=1).pack(fill="x")

        # ---- 하단 상태 바 (먼저 pack 해서 창이 작아져도 항상 보이게)
        self.status_bar = tk.Frame(r, bg=TB)
        self.status_bar.pack(side="bottom", fill="x")
        tk.Frame(r, bg=w.DIVIDER, height=1).pack(side="bottom", fill="x")
        sb = tk.Frame(self.status_bar, bg=TB)
        sb.pack(fill="x", padx=16, pady=10)
        self.summary_lbl = tk.Label(sb, text="", font=f["body"], bg=TB, fg=w.TEXT)
        self.summary_lbl.pack(side="left")
        btns = tk.Frame(sb, bg=TB)
        btns.pack(side="right")
        self.cancel_btn = w.RoundButton(btns, "취소", width=88, height=32, bg=TB, command=self.cancel_backup)
        self.cancel_btn.set_enabled(False)
        self.cancel_btn.pack(side="left", padx=(0, 8))
        self.start_btn = w.RoundButton(btns, "백업 시작", kind="primary", width=110, height=32,
                                       font=f["medium"], bg=TB, command=self.start_backup)
        self.start_btn.pack(side="left")
        self.activity = tk.Frame(sb, bg=TB)          # 진행률 또는 마지막 결과
        self.activity.pack(side="right", padx=20)
        self.progress = w.ThinProgress(self.activity, width=240, bg=TB)
        self.progress_lbl = tk.Label(self.activity, text="", font=f["small"], bg=TB, fg=w.SUB)
        self.result_row = tk.Frame(self.activity, bg=TB)
        self.result_lbl = tk.Label(self.result_row, text="", font=f["small"], bg=TB, fg=w.SUB)
        self.result_lbl.pack(side="left")
        w.RoundButton(self.result_row, "결과 보기", kind="plain", height=26, font=f["small"], bg=TB,
                      command=lambda: self.last_result and ResultDialog(self.root, self.last_result)
                      ).pack(side="left", padx=(4, 0))

        # ---- 필터 / 선택 버튼 줄
        sel = tk.Frame(r, bg=w.WHITE)
        sel.pack(fill="x", padx=16, pady=(10, 4))
        self.filter_seg = w.Segmented(sel, [n for n, _ in FILTERS], bg=w.WHITE, command=self.on_filter)
        self.filter_seg.pack(side="left")
        self.notice_lbl = tk.Label(sel, text="", font=f["small"], bg=w.WHITE, fg=w.SUB)
        self.notice_lbl.pack(side="left", padx=12)
        w.Tooltip(self.notice_lbl, lambda: ("Apple Music 구독으로 듣는 곡은 아이폰에 음원 파일이 없어서\n"
                                            "백업할 수 없습니다. 목록에 회색으로 표시됩니다.")
                  if self.notice_lbl.cget("text") else "")
        self.select_btns = []
        btn_row = tk.Frame(sel, bg=w.WHITE)
        btn_row.pack(side="right")
        for text, cmd in [("새 곡·변경만", self.select_default), ("전체 선택", lambda: self.set_all(True)),
                          ("전체 해제", lambda: self.set_all(False))]:
            b = w.RoundButton(btn_row, text, kind="plain", width=92, height=28, font=f["small"], bg=w.WHITE,
                              command=cmd)
            b.pack(side="left")
            self.select_btns.append(b)

        # ---- 목록 / 빈 화면
        self.body = tk.Frame(r, bg=w.WHITE)
        self.body.pack(fill="both", expand=True)
        self.list_frame = tk.Frame(self.body, bg=w.WHITE)
        self.tree = ttk.Treeview(self.list_frame, columns=[c[0] for c in COLUMNS], show="tree headings",
                                 style="Apple.Treeview", selectmode="extended")
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=46, minwidth=46, stretch=False, anchor="center")
        for key, text, width, anchor, stretch in COLUMNS:
            self.tree.heading(key, text=text, anchor=anchor, command=lambda k=key: self.on_sort(k))
            self.tree.column(key, width=width, anchor=anchor, stretch=stretch)
        self.tree.tag_configure("na", foreground=w.MUTED)
        scroll = ttk.Scrollbar(self.list_frame, orient="vertical", command=self.tree.yview,
                               style="Thin.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y", padx=(0, 4))
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<space>", self.on_space)

        self.empty = tk.Frame(self.body, bg=w.WHITE)
        inner = tk.Frame(self.empty, bg=w.WHITE)
        inner.place(relx=.5, rely=.42, anchor="center")
        self.empty_icon = tk.Label(inner, text=w.ICONS["phone"], font=f["icon_xl"], bg=w.WHITE, fg=w.MUTED)
        self.empty_icon.pack()
        self.empty_title = tk.Label(inner, text="", font=f["big"], bg=w.WHITE, fg=w.TEXT)
        self.empty_title.pack(pady=(10, 2))
        self.empty_msg = tk.Label(inner, text="", font=f["body"], bg=w.WHITE, fg=w.SUB, wraplength=460, justify="center")
        self.empty_msg.pack()
        self.empty_btn = w.RoundButton(inner, "다시 시도", width=110, height=32, bg=w.WHITE, command=self.refresh_device)
        self._show_empty("아이폰을 읽는 중…", "잠시만 기다려 주세요.", button=False)

    # ================================================================ 화면 전환
    def on_mode(self, index: int) -> None:
        busy = self._busy or (self.fill_page is not None and self.fill_page.busy)
        if busy:
            self.mode_seg.select(self.mode)
            messagebox.showinfo(APP_TITLE, "작업이 끝난 뒤에 전환할 수 있습니다.")
            return
        self.mode = index
        if index == 1:
            if self.fill_page is None:
                from tunekeeper.ui.fill_page import FillPage   # 처음 전환할 때만 불러옴
                factory = self.fill_page_factory or FillPage
                self.fill_page = factory(self.root, get_settings=lambda: self.settings,
                                         set_settings=self._set_settings, query=lambda: self.search.query)
            self.backup_page.pack_forget()
            self.device_group.pack_forget()
            self.fill_page.pack(fill="both", expand=True)
            self.fill_page.render()
        else:
            if self.fill_page is not None:
                self.fill_page.pack_forget()
            self.device_group.pack(side="left", after=self.mode_seg)
            self.backup_page.pack(fill="both", expand=True)
            self.render_list()

    def on_search(self) -> None:
        if self.mode == 1 and self.fill_page is not None:
            self.fill_page.render()
        else:
            self.render_list()

    def _app_logo(self, parent, bg) -> tk.Label:
        """툴바 앞 로고: 앱 아이콘(레코드판). 이미지가 없으면 음표 기호로 대신한다."""
        small = self.icon_dir / "icon_small.png" if self.icon_dir else None
        if small and small.is_file():
            try:
                self._logo_img = tk.PhotoImage(file=str(small))
                return tk.Label(parent, image=self._logo_img, bg=bg, bd=0)
            except tk.TclError:
                log.warning("툴바 로고를 읽지 못했습니다: %s", small, exc_info=True)
        return tk.Label(parent, text=w.ICONS["music"], font=self.f["icon_l"], bg=bg, fg=w.BLUE)

    def _path_item(self, parent, label, command, full_text, pad=(0, 0)):
        f = self.f
        fr = tk.Frame(parent, bg=w.WHITE)
        fr.pack(side="left", padx=pad)
        tk.Label(fr, text=w.ICONS["folder"], font=f["icon_s"], bg=w.WHITE, fg=w.BLUE).pack(side="left")
        tk.Label(fr, text=label, font=f["small"], bg=w.WHITE, fg=w.SUB).pack(side="left", padx=(6, 6))
        lbl = tk.Label(fr, text="", font=f["body"], bg=w.WHITE, fg=w.TEXT)
        lbl.pack(side="left")
        w.Tooltip(lbl, full_text)
        btn = w.RoundButton(fr, "변경", width=56, height=26, font=f["small"], bg=w.WHITE, command=command)
        btn.pack(side="left", padx=(8, 0))
        return lbl, btn

    def _show_empty(self, title: str, message: str, button: bool, icon: str = "phone") -> None:
        self.list_frame.pack_forget()
        self.empty_icon.configure(text=w.ICONS[icon], fg=w.MUTED if icon == "phone" else "#C45500")
        self.empty_title.configure(text=title)
        self.empty_msg.configure(text=message)
        if button:
            self.empty_btn.pack(pady=(16, 0))
        else:
            self.empty_btn.pack_forget()
        self.empty.pack(fill="both", expand=True)

    def _show_list(self) -> None:
        self.empty.pack_forget()
        self.list_frame.pack(fill="both", expand=True)

    # ================================================================ 설정
    def options(self) -> BackupOptions:
        return settings_service.to_options(self.settings)

    def _set_settings(self, **changes) -> None:
        self.settings = replace(self.settings, **changes)
        settings_service.save_settings(self.settings)

    def _record_dir_text(self) -> str:
        if self.settings.record_dir:
            return self.settings.record_dir
        if self.settings.backup_dir:
            return f"{self.options().resolved_record_dir} (기본값)"
        return "백업 폴더 안 .tunekeeper (기본값)"

    def _update_paths(self) -> None:
        backup = self.settings.backup_dir or "선택해 주세요"
        self.backup_path_lbl.configure(text=w.elide_middle(backup, self.f["body"], 260),
                                       fg=w.TEXT if self.settings.backup_dir else w.BLUE)
        record = self.settings.record_dir or "기본값 (.tunekeeper)"
        self.record_path_lbl.configure(text=w.elide_middle(record, self.f["body"], 200))

    def choose_backup_dir(self) -> None:
        path = filedialog.askdirectory(title="백업 폴더 선택", initialdir=self.settings.backup_dir or None)
        if path:
            self._set_settings(backup_dir=str(Path(path)))
            self._update_paths()
            self.recompute_statuses(reset_selection=True)

    def record_menu(self) -> None:
        menu = tk.Menu(self.root, tearoff=False, font=self.f["body"])
        menu.add_command(label="다른 폴더 선택…", command=self.choose_record_dir)
        menu.add_command(label="기본값으로 (백업 폴더 안 .tunekeeper)", command=self.reset_record_dir,
                         state="normal" if self.settings.record_dir else "disabled")
        b = self.record_dir_btn
        menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2)

    def choose_record_dir(self) -> None:
        path = filedialog.askdirectory(title="기록 폴더 선택", initialdir=self.settings.record_dir or None)
        if path:
            self._set_settings(record_dir=str(Path(path)))
            self._update_paths()
            self.recompute_statuses(reset_selection=True)

    def reset_record_dir(self) -> None:
        self._set_settings(record_dir="")
        self._update_paths()
        self.recompute_statuses(reset_selection=True)

    def on_tag_mode(self, index: int) -> None:
        self._set_settings(tag_mode=TAG_MODES[index])
        self.recompute_statuses(reset_selection=True)

    # ================================================================ 기기 / 목록
    def refresh_device(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.device_name.configure(text="기기 확인 중…")
        self.device_sub.configure(text="")
        if not self.scan:
            self._show_empty("아이폰을 읽는 중…", "잠시만 기다려 주세요.", button=False)
        self._set_busy(True, backup=False)

        def work():
            try:
                self.events.put(("scan_ok", scan_device()))
            except MuError as e:
                self.events.put(("scan_err", str(e)))
            except Exception as e:      # noqa: BLE001 — 예상 못한 오류도 화면에 알린다
                log.exception("기기 읽기 실패")
                self.events.put(("scan_err", f"예상하지 못한 오류: {e} (로그 확인)"))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def recompute_statuses(self, reset_selection: bool) -> None:
        if not self.scan:
            return
        try:
            self.statuses = plan_statuses(self.scan.tracks, self.options() if self.settings.backup_dir else None)
        except Exception as e:     # noqa: BLE001
            log.exception("상태 계산 실패")
            messagebox.showerror(APP_TITLE, f"백업 이력을 읽을 수 없습니다: {e}")
            return
        if reset_selection:
            self.checked = default_selection(self.statuses)
        else:
            self.checked &= {p for p, s in self.statuses.items() if s.selectable}
        self.filter_seg.set_options(filter_labels(self.statuses))
        n_apple = sum(s is PlanStatus.APPLE_MUSIC for s in self.statuses.values())
        self.notice_lbl.configure(text=f"Apple Music {n_apple}곡 백업 불가 ⓘ" if n_apple else "")
        self.render_list()

    def shown_tracks(self):
        if not self.scan:
            return []
        rows = visible_tracks(self.scan.tracks, self.statuses, self.search.query, FILTERS[self.filter_index][1])
        return sort_tracks(rows, self.statuses, self.sort_key, self.sort_desc)

    def _check_kind(self, pid: int) -> str:
        if not self.statuses.get(pid, PlanStatus.NO_FILE).selectable:
            return "na"
        return "on" if pid in self.checked else "off"

    def row_check(self, pid: int) -> str:
        """테스트/디버깅용: 화면에 보이는 체크 상태."""
        return self._check_kind(pid)

    def render_list(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for t in self.shown_tracks():
            status = self.statuses.get(t.pid, PlanStatus.NO_FILE)
            self.tree.insert("", "end", iid=str(t.pid), image=w.Images.circle(CHECK_SIZE, self._check_kind(t.pid)),
                             tags=("" if status.selectable else "na",),
                             values=(t.title, t.artist, t.album, status.value, size_text(t)))
        for key, text, *_ in COLUMNS:
            arrow = (" ↓" if self.sort_desc else " ↑") if key == self.sort_key else ""
            self.tree.heading(key, text=text + arrow)
        self.update_summary()

    def on_filter(self, index: int) -> None:
        self.filter_index = index
        self.render_list()

    def on_sort(self, key: str) -> None:
        if self.sort_key == key:
            if self.sort_desc:                      # 세 번째 클릭: 원래 순서로
                self.sort_key, self.sort_desc = None, False
            else:
                self.sort_desc = True
        else:
            self.sort_key, self.sort_desc = key, False
        self.render_list()

    def _toggle(self, pids: list[int], value: bool | None = None) -> None:
        for pid in pids:
            if not self.statuses.get(pid, PlanStatus.NO_FILE).selectable:
                continue
            on = (pid not in self.checked) if value is None else value
            (self.checked.add if on else self.checked.discard)(pid)
            if self.tree.exists(str(pid)):
                self.tree.item(str(pid), image=w.Images.circle(CHECK_SIZE, self._check_kind(pid)))
        self.update_summary()

    def on_tree_click(self, event) -> str | None:
        if self.tree.identify_region(event.x, event.y) == "heading":
            return None
        row, col = self.tree.identify_row(event.y), self.tree.identify_column(event.x)
        if row and col == "#0":
            if not self._backing_up:
                self._toggle([int(row)])
            return "break"
        return None

    def on_space(self, _event) -> str:
        if not self._backing_up:
            self._toggle([int(i) for i in self.tree.selection()])
        return "break"

    def set_all(self, value: bool) -> None:
        if self.scan and not self._backing_up:
            self._toggle([t.pid for t in self.shown_tracks()], value)

    def select_default(self) -> None:
        if self.scan and not self._backing_up:
            self.checked = default_selection(self.statuses)
            self.render_list()

    def update_summary(self) -> None:
        if not self.scan:
            self.summary_lbl.configure(text="")
            return
        count, download = selection_summary(self.scan.tracks, self.statuses, self.checked)
        pending = sum(s in (PlanStatus.NEW, PlanStatus.CHANGED) for s in self.statuses.values())
        if count == 0:
            text = "모든 곡이 백업되어 있습니다" if pending == 0 else "선택한 곡이 없습니다"
        else:
            text = f"선택 {count}곡 · 새로 받을 용량 {human_size(download)}"
        if self.settings.backup_dir:
            try:
                text += f" · 여유 {human_size(free_space(Path(self.settings.backup_dir)))}"
            except OSError:
                pass
        self.summary_lbl.configure(text=text)

    # ================================================================ 백업
    def start_backup(self) -> None:
        if not self.scan:
            messagebox.showinfo(APP_TITLE, "먼저 아이폰을 연결하고 새로고침을 눌러 주세요.")
            return
        if not self.settings.backup_dir:
            self.choose_backup_dir()
            if not self.settings.backup_dir:
                return
        pids = {p for p in self.checked if self.statuses.get(p, PlanStatus.NO_FILE).selectable}
        if not pids:
            messagebox.showinfo(APP_TITLE, "백업할 곡을 선택해 주세요.")
            return

        self.cancel_event = threading.Event()
        self._set_busy(True, backup=True)
        self._show_activity("progress")
        self.progress.set(0)
        self.progress_lbl.configure(text="기기에 연결하는 중…")
        options, udid, cancel = self.options(), self.scan.device.udid, self.cancel_event

        def work():
            try:
                result = backup_from_device(options, pids, udid=udid,
                                            on_progress=lambda p: self.events.put(("progress", p)), cancel=cancel)
                self.events.put(("backup_done", result))
            except MuError as e:
                self.events.put(("backup_err", str(e)))
            except Exception as e:     # noqa: BLE001
                log.exception("백업 실패")
                self.events.put(("backup_err", f"예상하지 못한 오류: {e} (로그 확인)"))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def cancel_backup(self) -> None:
        if self.cancel_event:
            self.cancel_event.set()
            self.progress_lbl.configure(text="취소하는 중… (받던 파일은 정리됩니다)")
            self.cancel_btn.set_enabled(False)

    def _show_activity(self, mode: str | None) -> None:
        for child in (self.progress, self.progress_lbl, self.result_row):
            child.pack_forget()
        if mode == "progress":
            self.progress.pack(anchor="w")
            self.progress_lbl.pack(anchor="w")
        elif mode == "result":
            self.result_row.pack(anchor="w")

    def _set_busy(self, busy: bool, backup: bool) -> None:
        self._busy = busy
        self._backing_up = busy and backup
        for b in (self.refresh_btn, self.start_btn, self.backup_dir_btn, self.record_dir_btn, *self.select_btns):
            b.set_enabled(not busy)
        self.tag_seg.set_enabled(not busy)
        self.mode_seg.set_enabled(not (busy and backup))
        self.cancel_btn.set_enabled(busy and backup)

    # ================================================================ 이벤트 처리
    def _poll(self) -> None:
        latest_progress = None
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "progress":
                    latest_progress = payload
                else:
                    latest_progress = None   # 완료/오류 이전의 진행률은 낡은 정보라 버린다
                    self._handle(kind, payload)
        except queue.Empty:
            pass
        if latest_progress and self._backing_up:
            self._show_progress(latest_progress)
        if self.closing and not (self.worker and self.worker.is_alive()):
            self.root.destroy()
            return
        self.root.after(POLL_MS, self._poll)

    def _handle(self, kind: str, payload) -> None:
        if kind == "scan_ok":
            self._set_busy(False, backup=False)
            self.scan = payload
            d = payload.device
            self.device_name.configure(text=d.name)
            self.device_sub.configure(text=f"iOS {d.ios_version} · {len(payload.tracks)}곡")
            self._show_list()
            self.recompute_statuses(reset_selection=True)
        elif kind == "scan_err":
            self._set_busy(False, backup=False)
            self.device_name.configure(text="연결 안 됨")
            self.device_sub.configure(text="")
            self.scan = None
            self.statuses, self.checked = {}, set()
            self.notice_lbl.configure(text="")
            self.update_summary()
            self._show_empty("아이폰을 읽을 수 없습니다", payload, button=True, icon="warning")
        elif kind == "backup_done":
            self._set_busy(False, backup=False)
            self._on_backup_done(payload)
        elif kind == "backup_err":
            self._set_busy(False, backup=False)
            self._show_activity(None)
            if not self.closing:
                messagebox.showerror(APP_TITLE, payload)

    def _show_progress(self, p: BackupProgress) -> None:
        ratio = p.bytes_done / p.bytes_total if p.bytes_total else p.index / max(p.total, 1)
        self.progress.set(ratio)
        name = w.elide_middle(f"{p.track.artist} - {p.track.title}", self.f["small"], 170)
        self.progress_lbl.configure(text=f"{p.index}/{p.total} · {name}")

    def _on_backup_done(self, result: BackupResult) -> None:
        self.last_result = result
        parts = [f"{o.value} {result.count(o)}" for o in (Outcome.COPIED, Outcome.UPDATED, Outcome.FAILED)
                 if result.count(o)]
        head = "백업 완료" if not result.stopped_reason else "백업 멈춤"
        self.result_lbl.configure(text=f"{head}" + (" · " + " · ".join(parts) if parts else " · 바뀐 곡 없음"),
                                  fg=w.DANGER if result.count(Outcome.FAILED) or result.stopped_reason else w.SUB)
        self._show_activity("result")
        self.recompute_statuses(reset_selection=True)
        if not self.closing:
            ResultDialog(self.root, result)

    @property
    def status_text(self) -> str:
        """테스트용: 상태 바 오른쪽에 보이는 글자."""
        if self.result_row.winfo_manager():
            return self.result_lbl.cget("text")
        return self.progress_lbl.cget("text") if self.progress_lbl.winfo_manager() else ""

    def on_close(self) -> None:
        fp = self.fill_page
        if fp is not None and fp.busy and fp.task == "save":
            if not messagebox.askyesno(APP_TITLE, "정보를 저장하는 중입니다. 지금 곡까지 저장하고 종료할까요?"):
                return
            fp.cancel()
            self.closing = True
            self.worker = fp.worker
            return          # 저장 스레드가 끝나면 _poll 에서 창을 닫는다
        if self._backing_up and self.worker and self.worker.is_alive():
            if self.closing:
                return      # 이미 종료 대기 중
            if not messagebox.askyesno(APP_TITLE, "백업이 진행 중입니다. 취소하고 종료할까요?"):
                return
            self.closing = True
            self.cancel_backup()
            return          # 받던 파일 정리가 끝나면 _poll 에서 창을 닫는다
        self.root.destroy()


class ResultDialog:
    _ORDER = [Outcome.COPIED, Outcome.UPDATED, Outcome.SKIPPED, Outcome.FAILED, Outcome.NOT_RUN,
              Outcome.APPLE_MUSIC, Outcome.NO_FILE]

    def __init__(self, parent: tk.Tk, result: BackupResult):
        f = w.fonts()
        win = tk.Toplevel(parent, bg=w.WHITE)
        win.title("백업 결과")
        win.transient(parent)
        win.resizable(False, False)
        frame = tk.Frame(win, bg=w.WHITE)
        frame.pack(fill="both", padx=24, pady=20)
        ok = not result.stopped_reason and not result.count(Outcome.FAILED)
        tk.Label(frame, text="백업이 끝났습니다" if not result.stopped_reason else "백업이 중간에 멈췄습니다",
                 font=f["big"], bg=w.WHITE, fg=w.TEXT).pack(anchor="w")
        if result.stopped_reason:
            tk.Label(frame, text=result.stopped_reason, font=f["small"], bg=w.WHITE, fg=w.DANGER,
                     wraplength=360, justify="left").pack(anchor="w", pady=(2, 0))
        grid = tk.Frame(frame, bg=w.WHITE)
        grid.pack(fill="x", pady=(14, 0))
        for i, o in enumerate(o for o in self._ORDER if result.count(o)):
            color = w.DANGER if o is Outcome.FAILED else w.TEXT
            tk.Label(grid, text=o.value, font=f["body"], bg=w.WHITE, fg=w.SUB).grid(row=i, column=0, sticky="w", pady=2)
            tk.Label(grid, text=f"{result.count(o)}곡", font=f["medium"], bg=w.WHITE, fg=color).grid(
                row=i, column=1, sticky="e", padx=(40, 0))
        if result.relinked:
            tk.Label(frame, text=f"아이폰에 다시 넣은 곡 {result.relinked}개를 기존 백업과 연결했습니다 "
                                 "(다시 받지 않음).", font=f["small"], bg=w.WHITE, fg=w.SUB,
                     wraplength=360, justify="left").pack(anchor="w", pady=(10, 0))
        if not ok and result.count(Outcome.FAILED):
            tk.Label(frame, text="실패한 곡의 사유는 리포트에서 확인할 수 있습니다.", font=f["small"],
                     bg=w.WHITE, fg=w.SUB).pack(anchor="w", pady=(10, 0))
        btns = tk.Frame(frame, bg=w.WHITE)
        btns.pack(fill="x", pady=(18, 0))
        w.RoundButton(btns, "백업 폴더 열기", width=116, height=32, bg=w.WHITE,
                      command=lambda: _open(result.backup_dir)).pack(side="left")
        w.RoundButton(btns, "리포트 열기", width=116, height=32, bg=w.WHITE,
                      command=lambda: _open(result.report_path)).pack(side="left", padx=8)
        w.RoundButton(btns, "닫기", kind="primary", width=80, height=32, bg=w.WHITE,
                      command=win.destroy).pack(side="right", padx=(24, 0))
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Return>", lambda e: win.destroy())
        win.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()


def _open(path: str) -> None:
    try:
        os.startfile(path)      # noqa: S606 — 탐색기/메모장으로 열기
    except OSError as e:
        messagebox.showerror(APP_TITLE, f"열 수 없습니다: {e}")


def _prepare_windows_process() -> None:
    """선명한 글자(DPI 인식) + 작업 표시줄이 python.exe 가 아닌 이 앱 아이콘으로 묶이게 한다."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TuneKeeper.App")
    except Exception:          # noqa: BLE001 — 지원하지 않는 환경이면 무시
        pass


def apply_icon(root: tk.Tk, ico: Path | None, png: Path | None) -> bool:
    """창 아이콘 적용. 파일이 없거나 읽을 수 없어도 프로그램은 계속 실행된다."""
    applied = False
    try:
        if ico and Path(ico).is_file():
            root.iconbitmap(default=str(ico))        # 이후 만드는 모든 창(결과 창 포함)에 적용
            applied = True
        if png and Path(png).is_file():
            root._icon_image = tk.PhotoImage(file=str(png))   # 참조 유지
            root.iconphoto(True, root._icon_image)
            applied = True
    except tk.TclError:
        log.warning("아이콘을 적용하지 못했습니다: %s / %s", ico, png, exc_info=True)
    return applied


def run(icon_dir: Path | None = None) -> None:
    _prepare_windows_process()
    root = tk.Tk()
    if icon_dir:
        apply_icon(root, Path(icon_dir) / "icon.ico", Path(icon_dir) / "icon.png")
    w.apply_styles(root)
    root.option_add("*Font", w.fonts()["body"])
    MainWindow(root, icon_dir=icon_dir)
    root.mainloop()
