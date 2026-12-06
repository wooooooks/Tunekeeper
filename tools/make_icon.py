"""앱 아이콘 생성 (개발용 도구, Pillow 필요 — 실행 파일에는 포함되지 않음).

python tools/make_icon.py preview          → spikes/out/icons/ 에 후보 미리보기
python tools/make_icon.py build <후보번호>  → assets/icon.ico, assets/icon.png 생성
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

S = 1024                     # 그리는 해상도 (줄여서 쓰면 테두리가 매끄러워진다)
FONTS = Path("C:/Windows/Fonts")
SYMBOL = str(FONTS / "seguisym.ttf")
ICONFONT = str(FONTS / "SegoeIcons.ttf")
ROOT = Path(__file__).resolve().parent.parent


def hexc(c: str, a: int = 255):
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), a


def gradient(c1: str, c2: str, size=S, diagonal=False) -> Image.Image:
    g = Image.new("RGBA", (size, size))
    a, b = hexc(c1), hexc(c2)
    px = g.load()
    for y in range(size):
        for x in range(size) if diagonal else [0]:
            t = ((x + y) / (2 * size)) if diagonal else y / size
            col = tuple(round(a[k] + (b[k] - a[k]) * t) for k in range(4))
            if diagonal:
                px[x, y] = col
            else:
                for xx in range(size):
                    px[xx, y] = col
    return g


def squircle_mask(margin=0.04, radius=0.225) -> Image.Image:
    m = Image.new("L", (S, S), 0)
    d = int(S * margin)
    ImageDraw.Draw(m).rounded_rectangle((d, d, S - d, S - d), radius=int(S * radius), fill=255)
    return m


def base(c1: str, c2: str, diagonal=True) -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(gradient(c1, c2, diagonal=diagonal), (0, 0), squircle_mask())
    # 위쪽에 아주 옅은 광택
    gloss = Image.new("RGBA", (S, S), (255, 255, 255, 0))
    gd = ImageDraw.Draw(gloss)
    for i in range(S // 2):
        gd.line([(0, i), (S, i)], fill=(255, 255, 255, int(28 * (1 - i / (S / 2)))))
    img.alpha_composite(Image.composite(gloss, Image.new("RGBA", (S, S), (0, 0, 0, 0)), squircle_mask()))
    return img


def shadow(layer: Image.Image, offset=(0, 18), blur=28, alpha=70) -> Image.Image:
    a = layer.split()[3].point(lambda v: v * alpha // 255)
    sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sh.putalpha(a)
    sh = sh.filter(ImageFilter.GaussianBlur(blur))
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.alpha_composite(sh, offset)
    out.alpha_composite(layer)
    return out


def glyph(text: str, font: str, size: int, fill, center=(S // 2, S // 2)) -> Image.Image:
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(center, text, font=ImageFont.truetype(font, size), fill=fill, anchor="mm")
    return layer


def _bezier(p0, p1, p2, n):
    return [((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
             (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]) for t in (i / n for i in range(n + 1))]


def shield_points(cx, top, w, h, n=40):
    """방패 윤곽: 둥근 어깨 + 곧은 옆선 + 아래로 모이는 곡선."""
    l, r, rad = cx - w / 2, cx + w / 2, w * 0.16
    side_end = top + h * 0.42
    pts = []
    pts += _bezier((l, top + rad), (l, top), (l + rad, top), n)              # 왼쪽 어깨
    pts += _bezier((r - rad, top), (r, top), (r, top + rad), n)              # 오른쪽 어깨
    pts += [(r, side_end)]
    pts += _bezier((r, side_end), (r, top + h * 0.80), (cx, top + h), n)    # 오른쪽 아래 곡선
    pts += _bezier((cx, top + h), (l, top + h * 0.80), (l, side_end), n)    # 왼쪽 아래 곡선
    return pts


# ------------------------------------------------------------------ 후보
def icon1() -> Image.Image:
    """방패 + 음표: 파랑→남색. '음원을 지킨다'를 가장 직접적으로 표현."""
    img = base("#3D9BFF", "#4B3FD8")
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).polygon(shield_points(S / 2, S * 0.20, S * 0.56, S * 0.64), fill=(255, 255, 255, 255))
    note = glyph("\u266B", SYMBOL, int(S * 0.36), hexc("#3A6FF0"), center=(S // 2, int(S * 0.50)))
    sh.alpha_composite(note)
    img.alpha_composite(shadow(sh))
    return img


def icon2() -> Image.Image:
    """음표 + 감싸는 화살표: 청록→파랑. '백업/보관' 느낌."""
    img = base("#2FC6C6", "#0A6CFF")
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    r, wdt = S * 0.30, int(S * 0.055)
    box = (S / 2 - r, S / 2 - r, S / 2 + r, S / 2 + r)
    d.arc(box, start=-60, end=230, fill="white", width=wdt)
    th = math.radians(-60)                        # 호의 시작점에 화살촉 (반시계 방향을 가리킴)
    px_, py_ = S / 2 + r * math.cos(th), S / 2 + r * math.sin(th)
    tx, ty = math.sin(th), -math.cos(th)          # 반시계 방향 접선
    nx, ny = math.cos(th), math.sin(th)           # 바깥쪽 법선
    L, half = S * 0.10, S * 0.075
    tip_ = (px_ + tx * L, py_ + ty * L)
    base_ = (px_ - tx * L * 0.15, py_ - ty * L * 0.15)
    d.polygon([tip_, (base_[0] + nx * half, base_[1] + ny * half), (base_[0] - nx * half, base_[1] - ny * half)],
              fill="white")
    layer.alpha_composite(glyph("\u266A", SYMBOL, int(S * 0.40), "white", center=(S // 2 - 6, int(S * 0.52))))
    img.alpha_composite(shadow(layer, blur=22, alpha=60))
    return img


def icon3(badge: bool = True, scale: float = 0.33, rim: bool = False) -> Image.Image:
    """레코드판 (+ 체크 배지): 그래파이트. 차분하고 '보관된 음반' 느낌.

    rim: 어두운 작업 표시줄에서도 테두리가 보이도록 옅은 밝은 테두리를 넣는다.
    """
    img = base("#4A4A4F", "#1C1C1E")
    if rim:
        d0 = int(S * 0.04)
        edge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(edge).rounded_rectangle((d0 + 4, d0 + 4, S - d0 - 4, S - d0 - 4), radius=int(S * 0.225) - 4,
                                               outline=(255, 255, 255, 60), width=10)
        img.alpha_composite(edge)
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    c, R = S / 2, S * scale
    d.ellipse((c - R, c - R, c + R, c + R), fill=hexc("#0F0F10"))
    for k in range(6):                            # 홈
        rr = R * (0.92 - k * 0.08)
        d.ellipse((c - rr, c - rr, c + rr, c + rr), outline=(255, 255, 255, 26), width=4)
    lr = R * 0.36
    d.ellipse((c - lr, c - lr, c + lr, c + lr), fill=hexc("#0A84FF"))
    hole = R * 0.055
    d.ellipse((c - hole, c - hole, c + hole, c + hole), fill=hexc("#1C1C1E"))
    # 광택 띠
    gl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(gl).pieslice((c - R, c - R, c + R, c + R), 200, 240, fill=(255, 255, 255, 30))
    layer.alpha_composite(gl)
    img.alpha_composite(shadow(layer, blur=24, alpha=90))
    if not badge:
        return img
    bx, by, br = S * 0.73, S * 0.73, S * 0.15   # 체크 배지
    badge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    bd.ellipse((bx - br - 14, by - br - 14, bx + br + 14, by + br + 14), fill=hexc("#1C1C1E"))
    bd.ellipse((bx - br, by - br, bx + br, by + br), fill=hexc("#34C759"))
    bd.line([(bx - br * .45, by + br * .02), (bx - br * .1, by + br * .38), (bx + br * .48, by - br * .32)],
            fill="white", width=int(S * 0.035), joint="curve")
    img.alpha_composite(badge)
    return img


def icon4() -> Image.Image:
    """흰 바탕 + 그라데이션 음표 + 자물쇠 배지: 밝고 미니멀."""
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    m = squircle_mask()
    img.paste(gradient("#FFFFFF", "#ECECF1", diagonal=False), (0, 0), m)
    ring = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d0 = int(S * 0.04)
    ImageDraw.Draw(ring).rounded_rectangle((d0, d0, S - d0, S - d0), radius=int(S * 0.225),
                                           outline=(0, 0, 0, 30), width=6)
    img.alpha_composite(ring)
    note_mask = glyph("\u266B", SYMBOL, int(S * 0.52), "white", center=(int(S * 0.47), int(S * 0.50))).split()[3]
    note = gradient("#3D9BFF", "#7A3FF2", diagonal=True)
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    layer.paste(note, (0, 0), note_mask)
    img.alpha_composite(shadow(layer, offset=(0, 12), blur=18, alpha=45))
    bx, by, br = S * 0.72, S * 0.72, S * 0.14
    badge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    bd.ellipse((bx - br - 12, by - br - 12, bx + br + 12, by + br + 12), fill="white")
    bd.ellipse((bx - br, by - br, bx + br, by + br), fill=hexc("#007AFF"))
    badge.alpha_composite(glyph("\uE72E", ICONFONT, int(br * 1.15), "white", center=(int(bx), int(by + 4))))
    img.alpha_composite(badge)
    return img


CANDIDATES = {"1": ("방패 + 음표", icon1), "2": ("음표 + 보관 화살표", icon2),
              "3": ("레코드판 + 체크", icon3), "4": ("흰 바탕 + 자물쇠", icon4),
              "3a": ("레코드판 (체크 없음)", lambda: icon3(badge=False)),
              "3b": ("레코드판 크게 (체크 없음)", lambda: icon3(badge=False, scale=0.38)),
              "3c": ("3b + 옅은 테두리", lambda: icon3(badge=False, scale=0.38, rim=True))}


def preview(out_dir: Path, keys: list[str] | None = None, name: str = "icon_candidates.png") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    label_font = ImageFont.truetype(str(FONTS / "NotoSansKR-VF.ttf"), 22)
    chosen = {k: CANDIDATES[k] for k in (keys or ["1", "2", "3", "4"])}
    cols, cell_w, cell_h = len(chosen), 420, 520
    sheet = Image.new("RGBA", (cols * cell_w, cell_h), hexc("#F5F5F7"))
    d = ImageDraw.Draw(sheet)
    for i, (key, (label, fn)) in enumerate(chosen.items()):
        big = fn()
        big.save(out_dir / f"icon{key}.png")
        x0 = i * cell_w
        sheet.alpha_composite(big.resize((256, 256), Image.LANCZOS), (x0 + 82, 30))
        d.text((x0 + cell_w // 2, 310), f"{key}. {label}", font=label_font, fill=hexc("#1D1D1F"), anchor="mm")
        # 작은 크기: 밝은 배경 / 어두운 작업표시줄 배경
        d.rounded_rectangle((x0 + 40, 350, x0 + cell_w - 40, 500), radius=14, fill=hexc("#202020"))
        x = x0 + 70
        for size in (48, 32, 24, 16):
            small = big.resize((size, size), Image.LANCZOS)
            sheet.alpha_composite(small, (x, 360 + (48 - size) // 2))
            d.text((x + size // 2, 470), str(size), font=ImageFont.truetype(str(FONTS / "NotoSansKR-VF.ttf"), 14),
                   fill=hexc("#AAAAAA"), anchor="mm")
            x += size + 34
    path = out_dir / name
    sheet.save(path)
    return path


def build(key: str) -> None:
    name, fn = CANDIDATES[key]
    big = fn()
    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)
    big.resize((256, 256), Image.LANCZOS).save(assets / "icon.png")
    big.resize((28, 28), Image.LANCZOS).save(assets / "icon_small.png")      # 툴바용
    big.save(assets / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"후보 {key}({name}) → assets/icon.ico, icon.png, icon_small.png")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        build(sys.argv[2])
    elif len(sys.argv) > 2 and sys.argv[1] == "preview":
        keys = sys.argv[2].split(",")
        print(preview(ROOT / "spikes" / "out" / "icons", keys, f"icon_compare_{'_'.join(keys)}.png"))
    else:
        print(preview(ROOT / "spikes" / "out" / "icons"))
