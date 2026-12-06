"""애플 느낌 위젯 (표준 라이브러리만 사용).

tkinter 캔버스 도형은 안티에일리어싱이 안 되어 모서리가 계단처럼 보인다.
그래서 둥근 사각형/원형 아이콘을 순수 파이썬으로 PNG(알파 포함)로 계산해서 그린다.
"""
from __future__ import annotations

import base64
import struct
import tkinter as tk
import tkinter.font as tkfont
import zlib
from tkinter import ttk

# ------------------------------------------------------------------ 색상
WHITE = "#FFFFFF"
TOOLBAR = "#F3F3F5"
LINE = "#E5E5EA"
DIVIDER = "#DCDCE0"
TEXT = "#1D1D1F"
SUB = "#86868B"
MUTED = "#AEAEB2"
BLUE = "#007AFF"
BLUE_HOVER = "#1A88FF"
BLUE_PRESS = "#0062CC"
FIELD = "#EBEBEF"
SELECT = "#E3EEFF"
DANGER = "#D70015"

ICON_FONT = "Segoe Fluent Icons"
ICONS = {"search": "", "refresh": "", "phone": "", "folder": "",
         "music": "", "warning": "", "sort_up": "", "sort_down": ""}

_fonts: dict | None = None


def fonts() -> dict:
    global _fonts
    if _fonts is None:
        fams = set(tkfont.families())
        base = "Noto Sans KR" if "Noto Sans KR" in fams else "맑은 고딕"
        medium = "Noto Sans KR Medium" if "Noto Sans KR Medium" in fams else base
        icon = ICON_FONT if ICON_FONT in fams else "Segoe MDL2 Assets"
        _fonts = {"body": (base, 10), "small": (base, 9), "medium": (medium, 10), "head": (medium, 9),
                  "title": (medium, 13), "big": (medium, 12), "icon": (icon, 11), "icon_s": (icon, 10),
                  "icon_l": (icon, 16), "icon_xl": (icon, 28)}
    return _fonts


def elide_middle(text: str, font, max_px: int) -> str:
    """가운데를 … 로 줄여 max_px 안에 맞춘다 (경로 표시용)."""
    f = tkfont.Font(font=font)
    if f.measure(text) <= max_px:
        return text
    lo, hi = 1, len(text)
    best = "…"
    while lo <= hi:
        keep = (lo + hi) // 2
        cand = text[: keep // 2] + "…" + text[len(text) - (keep - keep // 2):]
        if f.measure(cand) <= max_px:
            best, lo = cand, keep + 1
        else:
            hi = keep - 1
    return best


# ------------------------------------------------------------------ PNG 생성
def _rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _png(w: int, h: int, rows: list[bytes]) -> str:
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


_SS = 4  # 픽셀당 4x4 샘플
_corner_cache: dict = {}


def _corner(r: int, bw: int):
    key = (r, bw)
    if key not in _corner_cache:
        table = []
        for py in range(r):
            row = []
            for px in range(r):
                o = i = 0
                for a in range(_SS):
                    for b in range(_SS):
                        x, y = px + (a + .5) / _SS, py + (b + .5) / _SS
                        d = ((x - r) ** 2 + (y - r) ** 2) ** .5
                        o += d <= r
                        i += d <= r - bw
                row.append((o / _SS ** 2, i / _SS ** 2))
            table.append(row)
        _corner_cache[key] = table
    return _corner_cache[key]


def _mix(fill, border, outer, inner) -> bytes:
    if outer <= 0:
        return b"\x00\x00\x00\x00"
    t = inner / outer
    return bytes([round(border[k] * (1 - t) + fill[k] * t) for k in range(3)] + [round(255 * outer)])


def rounded_png(w: int, h: int, r: int, fill: str, border: str | None = None, bw: int = 1) -> str:
    w, h = max(w, 2), max(h, 2)
    r = max(0, min(r, w // 2, h // 2))
    F = _rgb(fill)
    B = _rgb(border) if border else F
    bw = bw if border else 0
    fpx, bpx = bytes(list(F) + [255]), bytes(list(B) + [255])
    corner = _corner(r, bw) if r else []
    mid = bpx * bw + fpx * (w - 2 * bw) + bpx * bw if w > 2 * bw else bpx * w
    rows = []
    for y in range(h):
        if r and (y < r or y >= h - r):
            cy = y if y < r else h - 1 - y
            straight = bpx if cy < bw else fpx
            left = b"".join(_mix(F, B, *corner[cy][cx]) for cx in range(r))
            right = b"".join(_mix(F, B, *corner[cy][r - 1 - k]) for k in range(r))
            rows.append(left + straight * (w - 2 * r) + right)
        elif y < bw or y >= h - bw:
            rows.append(bpx * w)
        else:
            rows.append(mid)
    return _png(w, h, rows)


def circle_png(size: int, kind: str) -> str:
    """kind: on(파란 원+흰 체크) / off(회색 테두리 원) / na(옅은 회색 점)"""
    c, rad = size / 2, size / 2 - 1
    blue, gray, white, light = _rgb(BLUE), _rgb("#C7C7CC"), (255, 255, 255), _rgb("#D8D8DC")
    seg = [((.28, .52), (.44, .68)), ((.44, .68), (.73, .36))]

    def dist_seg(x, y, a, b):
        ax, ay, bx, by = a[0] * size, a[1] * size, b[0] * size, b[1] * size
        dx, dy = bx - ax, by - ay
        t = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        return ((x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2) ** .5

    rows = []
    for py in range(size):
        row = b""
        for px in range(size):
            acc = [0.0, 0.0, 0.0, 0]
            for a in range(_SS):
                for b in range(_SS):
                    x, y = px + (a + .5) / _SS, py + (b + .5) / _SS
                    d = ((x - c) ** 2 + (y - c) ** 2) ** .5
                    col = None
                    if kind == "on" and d <= rad:
                        col = white if min(dist_seg(x, y, *s) for s in seg) <= size * .07 else blue
                    elif kind == "off" and rad - 1.4 <= d <= rad:
                        col = gray
                    elif kind == "na" and d <= rad * .28:
                        col = light
                    if col:
                        acc[0] += col[0]; acc[1] += col[1]; acc[2] += col[2]; acc[3] += 1
            n = acc[3]
            row += (bytes([round(acc[0] / n), round(acc[1] / n), round(acc[2] / n), round(255 * n / _SS ** 2)])
                    if n else b"\x00\x00\x00\x00")
        rows.append(row)
    return _png(size, size, rows)


class Images:
    """PhotoImage 는 참조가 사라지면 화면에서 지워지므로 여기에 모아 둔다.

    이미지는 만든 Tk 인스턴스에 속하므로, Tk 가 새로 만들어지면 캐시를 비운다.
    """
    _cache: dict = {}
    _owner = None

    @classmethod
    def _check_owner(cls):
        root = tk._default_root
        if root is not cls._owner:
            cls._cache.clear()
            cls._owner = root

    @classmethod
    def rounded(cls, w, h, r, fill, border=None, bw=1):
        cls._check_owner()
        key = ("r", w, h, r, fill, border, bw)
        if key not in cls._cache:
            cls._cache[key] = tk.PhotoImage(data=rounded_png(w, h, r, fill, border, bw))
        return cls._cache[key]

    @classmethod
    def circle(cls, size, kind):
        cls._check_owner()
        key = ("c", size, kind)
        if key not in cls._cache:
            cls._cache[key] = tk.PhotoImage(data=circle_png(size, kind))
        return cls._cache[key]


# ------------------------------------------------------------------ 위젯
class Tooltip:
    def __init__(self, widget, text_fn):
        self.widget, self.text_fn, self.tip, self.job = widget, text_fn, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _):
        self.job = self.widget.after(500, self._show)

    def _show(self):
        text = self.text_fn()
        if not text:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=text, bg="#FFFFFF", fg=TEXT, font=fonts()["small"], bd=1, relief="solid",
                 padx=8, pady=4).pack()

    def _hide(self, _=None):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None


class RoundButton(tk.Canvas):
    STYLES = {
        "primary": dict(fill=BLUE, hover=BLUE_HOVER, press=BLUE_PRESS, border=None, fg="#FFFFFF",
                        dis_fill="#B7D6FB", dis_fg="#FFFFFF"),
        "secondary": dict(fill=WHITE, hover="#F2F2F5", press="#E6E6EB", border="#D2D2D7", fg=TEXT,
                          dis_fill=WHITE, dis_fg="#B5B5BA"),
        "plain": dict(fill=None, hover="#E8E8ED", press="#DCDCE1", border=None, fg=BLUE,
                      dis_fill=None, dis_fg="#B5B5BA"),
    }

    def __init__(self, parent, text="", command=None, kind="secondary", width=None, height=32,
                 font=None, icon=None, radius=8, bg=None):
        self.f = fonts()
        font = font or self.f["body"]
        bg = bg or parent.cget("bg")
        tw = tkfont.Font(font=font).measure(text) if text else 0
        width = width or max(tw + (32 if text else 0) + (22 if icon and text else 0), height)
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.w, self.h, self.r, self.text, self.icon, self.font = width, height, radius, text, icon, font
        self.command, self.s, self.enabled, self.state_ = command, self.STYLES[kind], True, "normal"
        self.bind("<Enter>", lambda e: self._set("hover"))
        self.bind("<Leave>", lambda e: self._set("normal"))
        self.bind("<ButtonPress-1>", lambda e: self._set("press"))
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    def _set(self, st):
        self.state_ = st
        self._draw()

    def _release(self, e):
        inside = 0 <= e.x <= self.w and 0 <= e.y <= self.h
        self._set("hover" if inside else "normal")
        if inside and self.enabled and self.command:
            self.command()

    def invoke(self):
        if self.enabled and self.command:
            self.command()

    def set_enabled(self, on: bool):
        self.enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()

    def _draw(self):
        self.delete("all")
        s = self.s
        if not self.enabled:
            fill, fg = s["dis_fill"], s["dis_fg"]
        else:
            fill = {"normal": s["fill"], "hover": s["hover"], "press": s["press"]}[self.state_]
            fg = s["fg"]
        if fill:
            border = s["border"] if self.enabled else ("#E5E5EA" if s["border"] else None)
            self.create_image(0, 0, anchor="nw", image=Images.rounded(self.w, self.h, self.r, fill, border))
        cx, cy = self.w / 2, self.h / 2
        if self.icon and self.text:
            tw = tkfont.Font(font=self.font).measure(self.text)
            start = cx - (tw + 22) / 2
            self.create_text(start + 8, cy, text=ICONS[self.icon], font=self.f["icon_s"], fill=fg)
            self.create_text(start + 22 + tw / 2, cy, text=self.text, font=self.font, fill=fg)
        elif self.icon:
            self.create_text(cx, cy, text=ICONS[self.icon], font=self.f["icon"], fill=fg)
        else:
            self.create_text(cx, cy, text=self.text, font=self.font, fill=fg)


class SearchBox(tk.Canvas):
    """둥근 검색창. on_change(검색어) 로 알린다. 안내 문구는 검색어로 취급하지 않는다."""

    def __init__(self, parent, width=220, height=32, placeholder="검색", on_change=None, bg=None):
        self.f = fonts()
        bg = bg or parent.cget("bg")
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.create_image(0, 0, anchor="nw", image=Images.rounded(width, height, 8, FIELD))
        self.create_text(16, height / 2, text=ICONS["search"], font=self.f["icon_s"], fill=SUB)
        self.entry = tk.Entry(self, bd=0, relief="flat", bg=FIELD, fg=TEXT, font=self.f["body"],
                              insertbackground=TEXT, highlightthickness=0)
        self.create_window(32, height / 2, anchor="w", window=self.entry, width=width - 42)
        self.placeholder, self.on_change, self._ph = placeholder, on_change, False
        self._show_placeholder()
        self.entry.bind("<FocusIn>", self._focus_in)
        self.entry.bind("<FocusOut>", lambda e: self._show_placeholder() if not self.entry.get() else None)
        self.entry.bind("<KeyRelease>", lambda e: self._changed())
        self.entry.bind("<Escape>", lambda e: self.clear())
        self.bind("<Button-1>", lambda e: self.entry.focus_set())

    def _show_placeholder(self):
        self._ph = True
        self.entry.delete(0, "end")
        self.entry.insert(0, self.placeholder)
        self.entry.configure(fg=SUB)

    def _focus_in(self, _):
        if self._ph:
            self._ph = False
            self.entry.delete(0, "end")
            self.entry.configure(fg=TEXT)

    def _changed(self):
        if self.on_change:
            self.on_change(self.query)

    @property
    def query(self) -> str:
        return "" if self._ph else self.entry.get()

    def set_query(self, text: str):
        self._focus_in(None)
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self._changed()

    def clear(self):
        self.entry.delete(0, "end")
        self._changed()

    def focus(self):
        self.entry.focus_set()
        self.entry.select_range(0, "end")


class Segmented(tk.Canvas):
    """세그먼트 버튼. 각 칸의 폭은 글자 길이에 맞춘다."""

    def __init__(self, parent, options, selected=0, command=None, height=30, bg=None):
        self.f = fonts()
        bg = bg or parent.cget("bg")
        super().__init__(parent, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.h, self.selected, self.command, self.enabled = height, selected, command, True
        self.bind("<Button-1>", self._click)
        self.set_options(options)

    def set_options(self, options):
        self.options = list(options)
        meas = tkfont.Font(font=self.f["medium"])
        self.widths = [meas.measure(o) + 28 for o in self.options]
        self.lefts = [2 + sum(self.widths[:i]) for i in range(len(self.options))]
        self.w = sum(self.widths) + 4
        self.configure(width=self.w)
        self._draw()

    def _click(self, e):
        if not self.enabled:
            return
        i = next((k for k in range(len(self.options)) if e.x < self.lefts[k] + self.widths[k]),
                 len(self.options) - 1)
        if i != self.selected:
            self.select(i)
            if self.command:
                self.command(i)

    def select(self, i):
        self.selected = i
        self._draw()

    def set_enabled(self, on: bool):
        self.enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()

    def _draw(self):
        self.delete("all")
        self.create_image(0, 0, anchor="nw", image=Images.rounded(self.w, self.h, 8, FIELD))
        sel = self.selected
        self.create_image(self.lefts[sel], 2, anchor="nw",
                          image=Images.rounded(self.widths[sel], self.h - 4, 7, WHITE, "#DADADF"))
        for i, o in enumerate(self.options):
            color = (TEXT if i == sel else "#505055") if self.enabled else MUTED
            self.create_text(self.lefts[i] + self.widths[i] / 2, self.h / 2, text=o,
                             font=self.f["medium"] if i == sel else self.f["body"], fill=color)


class CheckToggle(tk.Frame):
    """동그라미 체크 + 글자. 누르면 켜고 끈다. command(새 값) 로 알린다."""

    def __init__(self, parent, text, value=True, command=None, bg=None, size=18):
        bg = bg or parent.cget("bg")
        super().__init__(parent, bg=bg, cursor="hand2")
        self.value, self.command, self.enabled, self.size = value, command, True, size
        self.icon = tk.Label(self, bg=bg, bd=0)
        self.icon.pack(side="left")
        self.label = tk.Label(self, text=text, font=fonts()["body"], bg=bg, fg=TEXT)
        self.label.pack(side="left", padx=(6, 0))
        for wdg in (self, self.icon, self.label):
            wdg.bind("<Button-1>", lambda e: self.toggle())
        self._draw()

    def toggle(self):
        if self.enabled:
            self.set(not self.value)
            if self.command:
                self.command(self.value)

    def set(self, value: bool):
        self.value = value
        self._draw()

    def set_enabled(self, on: bool):
        self.enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()

    def _draw(self):
        kind = ("on" if self.value else "off") if self.enabled else "na"
        self.icon.configure(image=Images.circle(self.size, kind))
        self.label.configure(fg=TEXT if self.enabled else MUTED)


class ThinProgress(tk.Canvas):
    def __init__(self, parent, width=220, height=6, bg=None):
        bg = bg or parent.cget("bg")
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.w, self.h, self.value, self._imgs = width, height, 0.0, []
        self._draw()

    def set(self, v: float):
        v = max(0.0, min(1.0, v))
        if abs(v - self.value) >= 0.002 or v in (0.0, 1.0):
            self.value = v
            self._draw()

    def _draw(self):
        self.delete("all")
        track = tk.PhotoImage(data=rounded_png(self.w, self.h, self.h // 2, "#E3E3E8"))
        self._imgs = [track]
        self.create_image(0, 0, anchor="nw", image=track)
        fw = int(self.w * self.value)
        if fw >= self.h:
            bar = tk.PhotoImage(data=rounded_png(fw, self.h, self.h // 2, BLUE))
            self._imgs.append(bar)
            self.create_image(0, 0, anchor="nw", image=bar)


def apply_styles(root) -> None:
    f = fonts()
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure("Apple.Treeview", background=WHITE, fieldbackground=WHITE, foreground=TEXT, borderwidth=0,
                 rowheight=34, font=f["body"], relief="flat")
    st.map("Apple.Treeview", background=[("selected", SELECT)], foreground=[("selected", TEXT)])
    st.layout("Apple.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    st.configure("Apple.Treeview.Heading", background=WHITE, foreground=SUB, font=f["head"],
                 relief="flat", borderwidth=0, padding=(6, 6))
    st.map("Apple.Treeview.Heading", background=[("active", "#F5F5F7")])
    st.layout("Thin.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"children": [
        ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})], "sticky": "ns"})])
    st.configure("Thin.Vertical.TScrollbar", troughcolor=WHITE, background="#C9C9CE", bordercolor=WHITE,
                 lightcolor="#C9C9CE", darkcolor="#C9C9CE", arrowsize=8, width=8, relief="flat")
    st.map("Thin.Vertical.TScrollbar", background=[("active", "#A9A9AE")])
