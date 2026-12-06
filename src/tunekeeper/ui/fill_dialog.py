"""곡 정보 확인 팝업: 후보 고르기, 직접 검색, 값 고치기, 가사 미리보기/붙여넣기, 확정 → 다음."""
from __future__ import annotations

import base64
import tkinter as tk
from dataclasses import replace
from tkinter import messagebox

from tunekeeper.app import fill_service
from tunekeeper.app.fill_service import FillItem, effective_values, existing_fields
from tunekeeper.domain.errors import MuError
from tunekeeper.domain.fill import FillStatus, line_count
from tunekeeper.domain.tags import TagValues
from tunekeeper.ui import widgets as w
from tunekeeper.ui.fill_model import display_lyrics

WARN_FG = "#C45500"
OK_FG = "#248A3D"
LOCKED_BG = "#F5F5F7"
ART = 140
THUMB = 40
FIELD_ATTR = {"track": "track_number", "disc": "disc_number"}
ART_HINT = "Ctrl+V · 이미지 붙여넣기"
STATUS_COLOR = {FillStatus.REVIEW: WARN_FG, FillStatus.NOT_FOUND: WARN_FG, FillStatus.ERROR: w.DANGER,
                FillStatus.AUTO: OK_FG, FillStatus.CONFIRMED: OK_FG, FillStatus.SAVED: w.SUB, FillStatus.PENDING: w.SUB}
FIELDS = [("title", "곡명"), ("artist", "아티스트"), ("album", "앨범"), ("album_artist", "앨범 아티스트"),
          ("year", "연도"), ("track", "트랙"), ("disc", "디스크"), ("genre", "장르")]


def _pair_text(n, total) -> str:
    if not n:
        return ""
    return f"{n} / {total}" if total else str(n)


def parse_pair(text: str) -> tuple[int | None, int | None]:
    parts = [p.strip() for p in text.replace("/", " / ").split("/")]
    nums = [int(p) if p.isdigit() else None for p in parts[:2]] + [None, None]
    return nums[0], nums[1]


def _photo(png: bytes | None):
    if not png:
        return None
    try:
        return tk.PhotoImage(data=base64.b64encode(png))
    except tk.TclError:
        return None


class FillDialog:
    def __init__(self, page, order: list[int], start: int):
        self.page, self.order = page, order
        self.pos = order.index(start) if start in order else 0
        self.f = w.fonts()
        self.svc = page.service
        top = page.winfo_toplevel()
        win = self.win = tk.Toplevel(page, bg=w.WHITE)
        win.title("곡 정보 확인")
        win.transient(top)
        win.geometry(f"860x660+{top.winfo_rootx() + 90}+{top.winfo_rooty() + 30}")
        win.minsize(760, 560)
        self._images = []          # PhotoImage 참조 유지
        self._build()
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Return>", self._on_return)
        win.bind("<Prior>", lambda e: self.go(-1))
        win.bind("<Next>", lambda e: self.go(1))
        win.bind("<Control-v>", self._on_paste)
        win.bind("<Control-V>", self._on_paste)
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.show()
        win.grab_set()
        win.focus_set()

    # ---------------------------------------------------------------- 구성
    def _build(self) -> None:
        f, win, TB = self.f, self.win, w.TOOLBAR
        hd = tk.Frame(win, bg=TB)
        hd.pack(fill="x")
        h = tk.Frame(hd, bg=TB)
        h.pack(fill="x", padx=16, pady=10)
        self.status_lbl = tk.Label(h, text="", font=f["medium"], bg=TB)
        self.status_lbl.pack(side="left")
        self.pos_lbl = tk.Label(h, text="", font=f["body"], bg=TB, fg=w.SUB)
        self.pos_lbl.pack(side="left", padx=8)
        # 파일명은 드래그해서 복사할 수 있게 읽기 전용 입력칸으로
        self.file_lbl = tk.Entry(h, font=f["body"], bd=0, relief="flat", fg=w.TEXT, readonlybackground=TB,
                                 highlightthickness=0, width=48)
        self.file_lbl.pack(side="left", padx=8, fill="x", expand=True)
        self.next_btn = w.RoundButton(h, "다음 ›", width=70, height=28, bg=TB, command=lambda: self.go(1))
        self.next_btn.pack(side="right")
        self.prev_btn = w.RoundButton(h, "‹ 이전", width=70, height=28, bg=TB, command=lambda: self.go(-1))
        self.prev_btn.pack(side="right", padx=6)
        tk.Frame(win, bg=w.DIVIDER, height=1).pack(fill="x")

        ft = tk.Frame(win, bg=TB)
        ft.pack(side="bottom", fill="x")
        tk.Frame(win, bg=w.DIVIDER, height=1).pack(side="bottom", fill="x")
        fb = tk.Frame(ft, bg=TB)
        fb.pack(fill="x", padx=16, pady=10)
        self.hint_lbl = tk.Label(fb, text="Enter 확정 · Esc 닫기 · PgUp/PgDn 이전/다음", font=f["small"], bg=TB, fg=w.SUB)
        self.hint_lbl.pack(side="left")
        self.confirm_btn = w.RoundButton(fb, "이 정보로 확정 → 다음", kind="primary", height=32, font=f["medium"],
                                         bg=TB, command=self.confirm)
        self.confirm_btn.pack(side="right")
        self.skip_btn = w.RoundButton(fb, "건너뛰기", height=32, bg=TB, command=lambda: self.go(1))
        self.skip_btn.pack(side="right", padx=8)
        # 저장한 곡: 눌러야 검색·수정할 수 있다 (실수로 다시 저장하지 않게)
        self.reopen_btn = w.RoundButton(fb, "다시 고치기", height=32, bg=TB, command=self.reopen)

        body = tk.Frame(win, bg=w.WHITE)
        body.pack(fill="both", expand=True, padx=16, pady=14)

        # 왼쪽: 아트·이유·후보·직접 검색
        left = tk.Frame(body, bg=w.WHITE, width=370)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        top = tk.Frame(left, bg=w.WHITE)
        top.pack(fill="x")
        art_col = tk.Frame(top, bg=w.WHITE)
        art_col.pack(side="left", anchor="n")
        self.art_lbl = tk.Label(art_col, bg=w.WHITE, bd=0, cursor="hand2")
        self.art_lbl.pack()
        self.art_hint = tk.Label(art_col, text=ART_HINT, font=f["small"], bg=w.WHITE, fg=w.MUTED)
        self.art_hint.pack(pady=(3, 0))
        for wdg in (self.art_lbl, self.art_hint):
            wdg.bind("<Button-1>", lambda e: self.win.focus_set())     # 표지를 누르고 Ctrl+V
            wdg.bind("<Button-3>", self.art_menu)
        w.Tooltip(self.art_lbl, lambda: "인터넷에서 '이미지 복사'하거나 탐색기에서 이미지 파일을 복사한 뒤\n"
                                        "표지를 누르고 Ctrl+V 하면 이 곡의 앨범 아트로 넣습니다.\n"
                                        "오른쪽 클릭: 붙여넣기 / 붙여넣은 이미지 지우기")
        info = tk.Frame(top, bg=w.WHITE)
        info.pack(side="left", padx=14, anchor="n", fill="x", expand=True)
        tk.Label(info, text="상태", font=f["head"], bg=w.WHITE, fg=w.SUB).pack(anchor="w")
        # 상태 설명도 드래그해서 복사할 수 있게 (읽기 전용 글상자)
        self.reason_lbl = tk.Text(info, font=f["body"], bd=0, relief="flat", bg=w.WHITE, fg=w.TEXT, wrap="word",
                                  width=24, height=8, highlightthickness=0, cursor="xterm")
        self.reason_lbl.pack(anchor="w", pady=(4, 0), fill="x")
        ch = tk.Frame(left, bg=w.WHITE)
        ch.pack(fill="x", pady=(14, 4))
        tk.Label(ch, text="검색 후보", font=f["head"], bg=w.WHITE, fg=w.SUB).pack(side="left")
        tk.Label(ch, text="클릭: 고르기 · 오른쪽 클릭: 곡명/아티스트 넣기·복사", font=f["small"], bg=w.WHITE,
                 fg=w.MUTED).pack(side="right")
        self.cand_box = tk.Frame(left, bg=w.WHITE)
        self.cand_box.pack(fill="x")
        again = tk.Frame(left, bg=w.WHITE)
        again.pack(fill="x", side="bottom", pady=(8, 0))
        self.search_box = w.SearchBox(again, width=286, placeholder="직접 검색 (예: 아이유 밤편지)", bg=w.WHITE)
        self.search_box.pack(side="left")
        self.search_box.entry.bind("<Return>", lambda e: (self.manual_search(), "break")[1])
        self.search_btn = w.RoundButton(again, "검색", width=64, height=32, bg=w.WHITE, command=self.manual_search)
        self.search_btn.pack(side="right")

        tk.Frame(body, bg=w.LINE, width=1).pack(side="left", fill="y", padx=16)

        # 오른쪽: 적용할 정보·가사
        right = tk.Frame(body, bg=w.WHITE)
        right.pack(side="left", fill="both", expand=True)
        rh = tk.Frame(right, bg=w.WHITE)
        rh.pack(fill="x")
        tk.Label(rh, text="적용할 정보 (직접 수정 가능)", font=f["head"], bg=w.WHITE, fg=w.SUB).pack(side="left")
        self.swap_btn = w.RoundButton(rh, "곡명 ↔ 아티스트", kind="plain", height=24, font=f["small"], bg=w.WHITE,
                                      command=self.swap)
        self.swap_btn.pack(side="right")
        w.Tooltip(self.swap_btn, lambda: "파일명이 '곡명 - 아티스트' 순서였다면 눌러서 바로잡으세요")
        form = tk.Frame(right, bg=w.WHITE)
        form.pack(fill="x", pady=(6, 0))
        self.entries, self.src_lbls, self.reset_lbls = {}, {}, {}
        self._base, self._src0, self._locked = {}, {}, set()
        self._shown: dict[str, str] = {}          # 곡을 보여 줄 때의 칸 값 (고쳤는지 판단용)
        for i, (key, label) in enumerate(FIELDS):
            tk.Label(form, text=label, font=f["small"], bg=w.WHITE, fg=w.SUB, width=11, anchor="w").grid(
                row=i, column=0, sticky="w", pady=2)
            e = tk.Entry(form, font=f["body"], bd=0, relief="flat", bg=w.WHITE, fg=w.TEXT, highlightthickness=1,
                         highlightbackground=w.LINE, highlightcolor=w.BLUE, disabledbackground=LOCKED_BG,
                         disabledforeground=w.SUB)
            e.grid(row=i, column=1, sticky="ew", pady=2, ipady=3)
            e.bind("<KeyRelease>", lambda ev, k=key: self._mark(k))
            e.bind("<<Paste>>", lambda ev, k=key: self.win.after_idle(lambda: self._mark(k)))
            src = tk.Label(form, text="", font=f["small"], bg=w.WHITE, width=5, anchor="w")
            src.grid(row=i, column=2, sticky="w", padx=(6, 0))
            rs = tk.Label(form, text="↺", font=f["body"], bg=w.WHITE, fg=w.BLUE, cursor="hand2")
            rs.grid(row=i, column=3, sticky="w")
            rs.bind("<Button-1>", lambda ev, k=key: self._reset_field(k))
            w.Tooltip(rs, lambda: "원래 값으로 되돌리기")
            rs.grid_remove()
            self.entries[key], self.src_lbls[key], self.reset_lbls[key] = e, src, rs
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, minsize=16)

        lh = tk.Frame(right, bg=w.WHITE)
        lh.pack(fill="x", pady=(12, 4))
        tk.Label(lh, text="가사", font=f["head"], bg=w.WHITE, fg=w.SUB).pack(side="left")
        self.lyr_src_lbl = tk.Label(lh, text="", font=f["small"], bg=w.WHITE, fg=w.MUTED)
        self.lyr_src_lbl.pack(side="left", padx=8)
        self.lyr_tg = w.CheckToggle(lh, "이 곡에 넣기", True, bg=w.WHITE)
        self.lyr_tg.pack(side="right")
        # 기존 가사가 있는 곡: 어느 가사를 저장할지 고르고, 누르면 아래에 미리 보여 준다
        self.lyr_seg = w.Segmented(lh, ["기존 가사", "가져온 가사"], height=26, bg=w.WHITE,
                                   command=self.on_lyrics_choice)
        self._lyr_loading: set[int] = set()       # 가사 DB를 찾는 중인 곡 (id)
        box = tk.Frame(right, bg=w.WHITE, highlightthickness=1, highlightbackground=w.LINE)
        box.pack(fill="both", expand=True)
        self.lyr_text = tk.Text(box, font=f["body"], bd=0, relief="flat", bg="#FAFAFC", fg=w.TEXT, height=8,
                                wrap="word", padx=10, pady=8, spacing1=2, undo=True)
        self.lyr_text.pack(fill="both", expand=True)

    # ---------------------------------------------------------------- 표시
    @property
    def idx(self) -> int:
        return self.order[self.pos]

    @property
    def item(self) -> FillItem:
        return self.page.items[self.idx]

    def show(self) -> None:
        it, target = self.item, self.page.target
        color = STATUS_COLOR.get(it.status, w.SUB)
        self.status_lbl.configure(text=it.status.value, fg=color)
        self.pos_lbl.configure(text=f"{self.pos + 1} / {len(self.order)}")
        self.file_lbl.configure(state="normal")
        self.file_lbl.delete(0, "end")
        self.file_lbl.insert(0, it.name)
        self.file_lbl.configure(state="readonly")
        self.prev_btn.set_enabled(self.pos > 0)
        self.next_btn.set_enabled(self.pos < len(self.order) - 1)
        reason = it.reason or {FillStatus.AUTO: "곡명과 아티스트가 일치하는 곡을 찾았습니다.",
                               FillStatus.CONFIRMED: "확정한 곡입니다.",
                               FillStatus.SAVED: "이미 저장한 곡입니다.",
                               FillStatus.PENDING: "아직 찾지 않았습니다. 아래에서 직접 검색할 수 있습니다."
                               }.get(it.status, "")
        if target.is_backup:
            reason += ("\n\n백업 폴더: 이미 있는 항목(회색 칸)은 그대로 둡니다. 직접 고친 칸만 바뀝니다. "
                       "앨범 아트는 새로 바꿉니다.")
        self.reason_lbl.configure(state="normal")
        self.reason_lbl.delete("1.0", "end")
        self.reason_lbl.insert("1.0", reason)
        self.reason_lbl.configure(state="disabled")     # 글자는 못 고치지만 선택·복사(Ctrl+C)는 됨
        self._fill_form()
        self._fill_candidates()
        self._fill_lyrics()
        self._load_art()
        self.search_box.set_query(f"{it.query_artist} {it.query_title}".strip())
        self._sync_busy()

    @staticmethod
    def _form_values(v: TagValues) -> dict[str, str]:
        return {"title": v.title, "artist": v.artist, "album": v.album, "album_artist": v.album_artist,
                "year": str(v.year or ""), "track": _pair_text(v.track_number, v.track_count),
                "disc": _pair_text(v.disc_number, v.disc_count), "genre": v.genre}

    def _fill_form(self) -> None:
        """칸을 채운다. 모든 칸을 고칠 수 있고, 고친 칸은 '직접'으로 표시한다.

        백업 폴더에서 파일에 값이 있던 칸(회색)은 고치지 않으면 그대로 두고, 고치면 그 칸만 덮어쓴다.
        """
        it, target = self.item, self.page.target
        v = effective_values(target, it)
        vals = self._form_values(v)
        self._locked = {k for k, _ in FIELDS if FIELD_ATTR.get(k, k) in existing_fields(it)} \
            if target.is_backup else set()
        file_vals = self._form_values(effective_values(target, replace(it, edited_fields=set()))) \
            if self._locked else {}
        keep = self.page.keep_mine
        saved = it.status is FillStatus.SAVED
        for key, _ in FIELDS:
            e = self.entries[key]
            e.configure(state="normal")
            e.delete(0, "end")
            e.insert(0, vals[key])
            if key in self._locked:
                src, fg = "기존", w.SUB
                self._base[key] = file_vals[key]           # ↺ 는 파일의 원래 값으로
            else:
                if key in ("title", "artist") and keep and (it.query_title if key == "title" else it.query_artist):
                    src, fg = "내 값", w.BLUE
                elif key == "album_artist" and keep and v.album_artist and v.album_artist == v.artist:
                    src, fg = "내 값", w.BLUE
                elif it.candidate is not None and vals[key]:
                    src, fg = "검색", w.MUTED
                else:
                    src, fg = "", w.MUTED
                self._base[key] = vals[key]
            self._src0[key] = (src, fg)
            self._shown[key] = vals[key]
            self._mark(key)
            if saved:
                e.configure(state="disabled")

    def _mark(self, key: str) -> None:
        """칸 값이 원래와 다르면 '직접'(주황)·흰 바탕·↺ 표시, 같으면 원래 모습으로."""
        e = self.entries[key]
        edited = e.get().strip() != self._base.get(key, "").strip()
        if edited:
            self.src_lbls[key].configure(text="직접", fg=WARN_FG)
            e.configure(bg=w.WHITE, fg=w.TEXT)
            self.reset_lbls[key].grid()
        else:
            src, fg = self._src0.get(key, ("", w.MUTED))
            self.src_lbls[key].configure(text=src, fg=fg)
            locked = key in self._locked
            e.configure(bg=LOCKED_BG if locked else w.WHITE, fg=w.SUB if locked else w.TEXT)
            self.reset_lbls[key].grid_remove()

    def _reset_field(self, key: str) -> None:
        e = self.entries[key]
        if e.cget("state") != "normal":
            return
        e.delete(0, "end")
        e.insert(0, self._base.get(key, ""))
        self._mark(key)

    def _edited_fields(self) -> set[str]:
        """백업 폴더에서 원래 값이 있던 칸 중 직접 고친 칸 (TagValues 속성 이름)."""
        out = set()
        for key in self._locked:
            if self.entries[key].get().strip() != self._base.get(key, "").strip():
                attr = FIELD_ATTR.get(key, key)
                out.add(attr)
                if attr in ("track_number", "disc_number"):
                    out.add(attr.replace("number", "count"))
        return out

    def _fill_candidates(self) -> None:
        for c in self.cand_box.winfo_children():
            c.destroy()
        it = self.item
        if not it.candidates:
            tk.Label(self.cand_box, text="후보가 없습니다. 아래에서 직접 검색해 보세요.", font=self.f["small"],
                     bg=w.WHITE, fg=w.SUB).pack(anchor="w", pady=4)
            return
        for i, c in enumerate(it.candidates):
            sel = i == it.chosen
            bg = w.SELECT if sel else w.WHITE
            row = tk.Frame(self.cand_box, bg=bg, cursor="hand2")
            row.pack(fill="x", pady=1)
            thumb = tk.Label(row, image=w.Images.rounded(THUMB, THUMB, 6, "#D8D8DE"), bg=bg)
            thumb.pack(side="left", padx=6, pady=4)
            tx = tk.Frame(row, bg=bg)
            tx.pack(side="left", fill="x", expand=True)
            title = w.elide_middle(f"{c.title} · {c.artist}", self.f["body"], 280)
            sub = " · ".join(x for x in (c.album, str(c.year or ""),
                                         f"트랙 {c.track_number}/{c.track_count}" if c.track_number else "") if x)
            l1 = tk.Label(tx, text=title, font=self.f["body"], bg=bg, fg=w.TEXT, anchor="w")
            l1.pack(anchor="w", fill="x")
            l2 = tk.Label(tx, text=w.elide_middle(sub, self.f["small"], 280), font=self.f["small"], bg=bg,
                          fg=w.SUB, anchor="w")
            l2.pack(anchor="w", fill="x")
            for wdg in (row, thumb, tx, l1, l2):
                wdg.bind("<Button-1>", lambda e, k=i: self.choose(k))
                wdg.bind("<Button-3>", lambda e, k=i: self.cand_menu(e, k))
            self._load_thumb(thumb, c.artwork_url)

    def _load_thumb(self, label: tk.Label, url: str) -> None:
        if not url:
            return
        svc = self.svc

        def done(png):
            img = _photo(png)
            if img is not None and label.winfo_exists():
                self._images.append(img)
                label.configure(image=img)
        self.page.run_light(lambda: svc.preview_art(url, THUMB), done)

    def _load_art(self) -> None:
        placeholder = w.Images.rounded(ART, ART, 12, "#E5E5EA")
        self.art_lbl.configure(image=placeholder)
        it = self.item
        if it.custom_art:
            img = _photo(it.custom_preview)
            if img is not None:
                self._images.append(img)
                self.art_lbl.configure(image=img)
            self.art_hint.configure(text="붙여넣은 이미지", fg=WARN_FG)
            return
        self.art_hint.configure(text=ART_HINT, fg=w.MUTED)
        url = it.candidate.artwork_url if it.candidate else ""
        if not url:
            return
        idx, svc = self.idx, self.svc

        def done(png):
            img = _photo(png)
            if img is not None and self.win.winfo_exists() and self.idx == idx:
                self._images.append(img)
                self.art_lbl.configure(image=img)
        self.page.run_light(lambda: svc.preview_art(url, ART), done)

    def _fetched_label(self, it: FillItem) -> str:
        if it.lyrics:
            return "가져온 가사"
        return "가져온 가사 (찾는 중…)" if id(it) in self._lyr_loading else "가져온 가사 (없음)"

    def _fill_lyrics(self) -> None:
        it = self.item
        want, saved = self.page.want_lyrics, it.status is FillStatus.SAVED
        if it.existing_lyrics:
            self.lyr_tg.pack_forget()
            self.lyr_seg.set_options(["기존 가사", self._fetched_label(it)])
            self.lyr_seg.select(1 if it.use_fetched and it.lyrics and not it.lyrics_edited else 0)
            self.lyr_seg.set_enabled(want and not saved)
            self.lyr_src_lbl.pack_forget()                 # 버튼을 먼저 놓아야 글자에 밀려 잘리지 않음
            self.lyr_seg.pack(side="right")
            self.lyr_src_lbl.pack(side="left", padx=8)
        else:
            self.lyr_seg.pack_forget()
            self.lyr_tg.set(it.include_lyrics)
            self.lyr_tg.set_enabled(want and not saved)
            self.lyr_tg.pack(side="right")
        self._show_lyrics_text()
        # 기존 가사가 있는 곡은 [정보 찾기] 전이면 가사 DB를 아직 안 찾았다 → 이 곡만 찾는다
        if (want and not saved and it.existing_lyrics and not it.lyrics and not it.lyrics_searched
                and id(it) not in self._lyr_loading):
            self._lyr_loading.add(id(it))
            self.lyr_seg.set_options(["기존 가사", self._fetched_label(it)])
            idx, svc = self.idx, self.svc

            def done(item):
                self._lyr_loading.discard(id(item))
                if self.win.winfo_exists() and self.idx == idx:
                    self.lyr_seg.set_options(["기존 가사", self._fetched_label(item)])
            self.page.run_light(lambda: svc.ensure_lyrics(it), done)

    def _show_lyrics_text(self) -> None:
        """지금 저장될 가사를 아래 칸에 보여 준다 (미리보기)."""
        it = self.item
        if it.lyrics_edited:
            text = it.edited_lyrics
            src = f"직접 고친 가사 · {line_count(text)}줄 · 이 내용으로 저장"
        elif it.existing_lyrics and it.use_fetched and it.lyrics:
            text = it.lyrics
            src = f"{it.lyrics_source} · {it.lyrics_lines}줄 · 기존 대신 저장"
        elif it.existing_lyrics:
            text = it.existing_lyrics
            src = f"파일에 있던 가사 · {line_count(text)}줄 · 그대로 둠"
        elif it.lyrics:
            text, src = it.lyrics, f"{it.lyrics_source} · {it.lyrics_lines}줄"
        else:
            text = ""
            src = "찾지 못함 · 다른 곳의 가사를 붙여넣을 수 있습니다" if it.status is not FillStatus.PENDING else ""
        text = display_lyrics(text)
        t = self.lyr_text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("1.0", text)
        t.edit_reset()
        t.edit_modified(False)
        self._lyrics_shown = text
        if not self.page.want_lyrics:
            src = "'가사 넣기'가 꺼져 있습니다"
        self.lyr_src_lbl.configure(text=src)
        if it.status is FillStatus.SAVED:
            t.configure(state="disabled")

    def _lyrics_dirty(self) -> bool:
        return self.lyr_text.get("1.0", "end").strip() != self._lyrics_shown.strip()

    def on_lyrics_choice(self, index: int) -> None:
        it = self.item
        if index == 1 and not it.lyrics:
            self.lyr_seg.select(0)
            return
        if it.lyrics_edited or self._lyrics_dirty():
            if not messagebox.askyesno("곡 정보 확인", "직접 고친 가사가 사라집니다. 바꿀까요?", parent=self.win):
                self.lyr_seg.select(1 - index)
                return
            self.svc.clear_edited_lyrics(it)
        it.use_fetched = index == 1
        self._show_lyrics_text()
        self.page.refresh_row(self.idx)

    # ---------------------------------------------------------------- 앨범 아트 붙여넣기
    def _on_paste(self, event):
        if isinstance(event.widget, (tk.Entry, tk.Text)):
            return None                                   # 글자 칸에서는 보통 붙여넣기
        self.paste_art()
        return "break"

    def paste_art(self) -> None:
        it = self.item
        if it.status is FillStatus.SAVED or self.page.busy:
            return
        try:
            jpeg, preview = fill_service.clipboard_art(ART)
        except MuError as e:
            messagebox.showwarning("곡 정보 확인", str(e), parent=self.win)
            return
        self.svc.set_custom_art(it, jpeg, preview)
        self._load_art()

    def clear_art(self) -> None:
        self.svc.set_custom_art(self.item, None)
        self._load_art()

    def art_menu(self, event) -> None:
        it = self.item
        m = tk.Menu(self.win, tearoff=False, font=self.f["body"])
        state = "disabled" if it.status is FillStatus.SAVED else "normal"
        m.add_command(label="클립보드 이미지 붙여넣기 (Ctrl+V)", command=self.paste_art, state=state)
        if it.custom_art:
            m.add_command(label="붙여넣은 이미지 지우기", command=self.clear_art, state=state)
        m.tk_popup(event.x_root, event.y_root)

    def _sync_busy(self) -> None:
        busy = self.page.busy
        saved = self.item.status is FillStatus.SAVED
        for b in (self.search_btn, self.swap_btn):
            b.set_enabled(not busy and not saved)
        self.confirm_btn.set_enabled(not busy and not saved)
        if saved:
            self.reopen_btn.pack(side="right")
            self.reopen_btn.set_enabled(not busy)
        else:
            self.reopen_btn.pack_forget()
        self.hint_lbl.configure(text="검색 중…" if busy else "Enter 확정 · Esc 닫기 · PgUp/PgDn 이전/다음")

    # ---------------------------------------------------------------- 동작
    def _read_form(self) -> TagValues:
        g = {k: e.get().strip() for k, e in self.entries.items()}
        tn, tc = parse_pair(g["track"])
        dn, dc = parse_pair(g["disc"])
        year = int(g["year"][:4]) if g["year"][:4].isdigit() else None
        return TagValues(title=g["title"], artist=g["artist"], album=g["album"], album_artist=g["album_artist"],
                         track_number=tn, track_count=tc, disc_number=dn, disc_count=dc, year=year, genre=g["genre"])

    def _store_lyrics(self) -> None:
        it = self.item
        if self._lyrics_dirty():
            self.svc.set_lyrics(it, self.lyr_text.get("1.0", "end").strip())
        if not it.existing_lyrics:
            it.include_lyrics = self.lyr_tg.value

    def _apply(self) -> bool:
        """지금 화면의 값을 이 곡에 확정한다. 곡명이 비어 있으면 False."""
        values = self._read_form()
        if not values.title:
            messagebox.showwarning("곡 정보 확인", "곡명은 비워 둘 수 없습니다.", parent=self.win)
            return False
        self._store_lyrics()
        self.svc.confirm(self.item, values, self._edited_fields())
        self.page.refresh_row(self.idx)
        return True

    def confirm(self) -> None:
        if self.page.busy or self.item.status is FillStatus.SAVED:
            return
        if not self._apply():
            return
        if self.pos < len(self.order) - 1:
            self.pos += 1
            self.show()
        else:
            self._close_now()

    def reopen(self) -> None:
        """저장한 곡을 다시 검색·수정할 수 있게 연다."""
        it = self.item
        if it.status is not FillStatus.SAVED or self.page.busy:
            return
        if it.undo_ref is None and not it.candidates:     # 폴더를 열 때 '저장됨'으로 알아본 곡
            it.values = fill_service.file_values(it)
        it.status, it.checked = FillStatus.REVIEW, False
        it.reason = "저장한 곡을 다시 고칩니다. 검색하거나 칸을 고친 뒤 확정하세요."
        self.page.refresh_row(self.idx)
        self.show()

    def dirty(self) -> bool:
        """확정하지 않고 고친 내용이 있는지 (칸·가사·'이 곡에 넣기')."""
        it = self.item
        if it.status is FillStatus.SAVED or not self.win.winfo_exists():
            return False
        if any(e.get() != self._shown.get(k, "") for k, e in self.entries.items()):
            return True
        if self._lyrics_dirty():
            return True
        return not it.existing_lyrics and self.lyr_tg.value != it.include_lyrics

    def _leave_ok(self) -> bool:
        """다른 곡으로 가거나 닫기 전에: 고친 게 있으면 확정/버리기/머물기를 묻는다."""
        if not self.dirty():
            return True
        ans = messagebox.askyesnocancel(
            "곡 정보 확인", "고친 내용을 확정할까요?\n\n예: 확정하고 이동 · 아니요: 버리고 이동 · 취소: 그대로 머물기",
            parent=self.win)
        if ans is None:
            return False
        return self._apply() if ans else True

    def go(self, step: int) -> None:
        new = self.pos + step
        if 0 <= new < len(self.order) and not self.page.busy and self._leave_ok():
            self.pos = new
            self.show()

    def swap(self) -> None:
        t, a = self.entries["title"], self.entries["artist"]
        tv, av = t.get(), a.get()
        for e, v in ((t, av), (a, tv)):
            e.delete(0, "end")
            e.insert(0, v)
        aa = self.entries["album_artist"]
        if aa.cget("state") == "normal" and aa.get() == tv and "album_artist" not in self._locked:
            aa.delete(0, "end")
            aa.insert(0, av)
        for k in ("title", "artist", "album_artist"):
            self._mark(k)
        it = self.item
        it.query_title, it.query_artist = av, tv
        self.search_box.set_query(f"{tv} {av}".strip())

    def cand_menu(self, event, index: int) -> None:
        """후보 오른쪽 클릭: 곡명/아티스트를 입력칸에 넣거나 복사."""
        c = self.item.candidates[index]
        m = tk.Menu(self.win, tearoff=False, font=self.f["body"])
        m.add_command(label=f"곡명 넣기: {c.title}", command=lambda: self._put("title", c.title))
        m.add_command(label=f"아티스트 넣기: {c.artist}", command=lambda: self._put("artist", c.artist))
        if c.album:
            m.add_command(label=f"앨범 넣기: {c.album}", command=lambda: self._put("album", c.album))
        m.add_separator()
        m.add_command(label="곡명 복사", command=lambda: self._copy(c.title))
        m.add_command(label="아티스트 복사", command=lambda: self._copy(c.artist))
        m.add_command(label="'아티스트 곡명' 복사", command=lambda: self._copy(f"{c.artist} {c.title}"))
        m.tk_popup(event.x_root, event.y_root)

    def _put(self, key: str, value: str) -> None:
        e = self.entries[key]
        if e.cget("state") != "normal":
            return
        e.delete(0, "end")
        e.insert(0, value)
        self._mark(key)

    def _copy(self, text: str) -> None:
        self.win.clipboard_clear()
        self.win.clipboard_append(text)

    def choose(self, index: int) -> None:
        it = self.item
        if self.page.busy or index == it.chosen or it.status is FillStatus.SAVED:
            return
        idx, keep, lyr = self.idx, self.page.keep_mine, self.page.want_lyrics
        self._run(lambda: self.svc.choose(it, index, keep, lyr), idx)

    def manual_search(self) -> None:
        it = self.item
        term = self.search_box.query.strip()
        if not term or self.page.busy or it.status is FillStatus.SAVED:
            return
        idx, keep, lyr = self.idx, self.page.keep_mine, self.page.want_lyrics
        self._run(lambda: self.svc.manual_search(it, term, keep, lyr), idx)

    def _run(self, fn, idx: int) -> None:
        def done(_):
            self.page.refresh_row(idx)
            if self.win.winfo_exists() and self.idx == idx:
                self.show()
            elif self.win.winfo_exists():
                self._sync_busy()

        def failed(e):
            if self.win.winfo_exists():
                self._sync_busy()
                messagebox.showerror("곡 정보 확인", str(e), parent=self.win)

        if self.page.run_task("lookup", fn, done, failed):
            self._sync_busy()

    def _on_return(self, event):
        if event.widget in (self.lyr_text, self.search_box.entry, self.reason_lbl):
            return None
        self.confirm()
        return "break"

    def close(self) -> None:
        if self.win.winfo_exists() and not self.page.busy and not self._leave_ok():
            return
        self._close_now()

    def _close_now(self) -> None:
        if self.win.winfo_exists():
            self.win.grab_release()
            self.win.destroy()
        self.page.dialog = None
        self.page.render()
