"""클립보드의 이미지를 앨범 아트로 쓸 수 있게 바꾼다 (Pillow 사용).

- 인터넷에서 '이미지 복사'한 것: 클립보드에 그림이 들어 있다
- 탐색기에서 이미지 파일을 Ctrl+C 한 것: 클립보드에 파일 경로가 들어 있다
저장용은 JPEG(최대 MAX_SIDE), 화면용은 작은 PNG(tkinter 는 JPEG 를 못 그림)로 만든다.
"""
from __future__ import annotations

import io
from pathlib import Path

from tunekeeper.domain.errors import ArtImageError

MAX_SIDE = 600
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


def _open_clipboard():
    try:
        from PIL import Image, ImageGrab
    except ImportError as e:                      # pragma: no cover - 배포본엔 포함됨
        raise ArtImageError("이미지 처리 모듈(Pillow)이 없습니다") from e
    try:
        data = ImageGrab.grabclipboard()
    except Exception as e:  # noqa: BLE001 - 클립보드를 다른 프로그램이 쥐고 있는 경우 등
        raise ArtImageError(f"클립보드를 읽지 못했습니다: {e}") from e
    if isinstance(data, list):                    # 탐색기에서 복사한 파일
        files = [Path(p) for p in data if Path(p).suffix.lower() in IMAGE_SUFFIXES]
        if not files:
            raise ArtImageError("복사한 파일이 이미지가 아닙니다")
        try:
            data = Image.open(files[0])
            data.load()
        except OSError as e:
            raise ArtImageError(f"이미지를 열지 못했습니다: {e}") from e
    if data is None:
        raise ArtImageError("클립보드에 이미지가 없습니다. 이미지를 복사한 뒤 다시 눌러 주세요")
    return data


def convert(image, preview_size: int) -> tuple[bytes, bytes]:
    """Pillow 이미지 → (저장용 JPEG, 화면용 PNG)."""
    from PIL import Image
    img = image.convert("RGBA") if image.mode in ("P", "LA", "RGBA") else image.convert("RGB")
    if img.mode == "RGBA":                        # 투명 배경은 흰색으로
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
    if img.width < 50 or img.height < 50:
        raise ArtImageError(f"이미지가 너무 작습니다 ({img.width}×{img.height})")
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    prev = img.copy()
    prev.thumbnail((preview_size, preview_size), Image.LANCZOS)
    pout = io.BytesIO()
    prev.save(pout, "PNG")
    return out.getvalue(), pout.getvalue()


def read_clipboard_art(preview_size: int) -> tuple[bytes, bytes]:
    return convert(_open_clipboard(), preview_size)
