"""mutagen 으로 음원 파일 태그를 읽고 쓴다. 현재는 MP3(ID3)만 지원한다.

- 저장 형식은 ID3 v2.3 (Windows iTunes 호환), ID3 v1 은 제거
- 핵심 항목만 다루고 가사/앨범 아트/코멘트 등 다른 프레임은 그대로 둔다
- 단, apply_tags 에 art/lyrics 를 넘기면 앨범 아트(APIC)와 가사(USLT)도 기록한다
"""
from __future__ import annotations

from pathlib import Path

from mutagen.id3 import APIC, ID3, USLT, TALB, TCON, TIT2, TPE1, TPE2, TPOS, TRCK, TYER, ID3NoHeaderError

from tunekeeper.domain.errors import UnsupportedTagFormatError
from tunekeeper.domain.tags import TagChange, TagMode, TagValues

SUPPORTED_SUFFIXES = {".mp3"}

# (화면 이름, 읽기 프레임 후보, 쓰기 프레임 클래스)
_TEXT_FIELDS = [
    ("title", "곡명", ("TIT2",), TIT2),
    ("artist", "아티스트", ("TPE1",), TPE1),
    ("album", "앨범", ("TALB",), TALB),
    ("album_artist", "앨범 아티스트", ("TPE2",), TPE2),
    ("genre", "장르", ("TCON",), TCON),
    ("year", "연도", ("TDRC", "TYER"), TYER),
]


def supports(suffix: str) -> bool:
    return suffix.lower() in SUPPORTED_SUFFIXES


def _load(path: Path) -> ID3:
    try:
        return ID3(path)
    except ID3NoHeaderError:
        return ID3()


def _frame_text(tags: ID3, ids: tuple[str, ...]) -> str:
    for fid in ids:
        frame = tags.get(fid)
        if frame is None:
            continue
        if fid == "TCON":
            return ", ".join(frame.genres)
        text = str(frame.text[0]) if frame.text else ""
        return text[:4] if fid in ("TDRC", "TYER") else text
    return ""


def _pair(n: int | None, total: int | None) -> str:
    if not n:
        return ""
    return f"{n}/{total}" if total else str(n)


def _has_id3v1(path: Path) -> bool:
    with open(path, "rb") as f:
        f.seek(0, 2)
        if f.tell() < 128:
            return False
        f.seek(-128, 2)
        return f.read(3) == b"TAG"


def read_art(path: Path) -> bytes | None:
    """첫 번째 앨범 아트 이미지 (없으면 None)."""
    frames = _load(path).getall("APIC")
    return bytes(frames[0].data) if frames else None


def read_lyrics(path: Path) -> str:
    frames = _load(path).getall("USLT")
    return str(frames[0].text) if frames else ""


def audio_length(path: Path) -> float | None:
    """재생 시간(초). 읽지 못하면 None."""
    try:
        from mutagen.mp3 import MP3
        return float(MP3(path).info.length)
    except Exception:  # noqa: BLE001 - 깨진 파일은 비교 대상에서 뺀다
        return None


FINGERPRINT_CHUNK = 1024 * 1024


def audio_fingerprint(path: Path) -> str:
    """태그를 뺀 음원 부분의 지문 (앞뒤 1MB + 길이). 태그를 고치거나 이름을 바꿔도 그대로다."""
    import hashlib
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(10)
        start = 0
        if len(head) == 10 and head[:3] == b"ID3":
            start = 10 + ((head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | (head[9] & 0x7F))
            if head[5] & 0x10:                    # 꼬리 머리말(footer)
                start += 10
        end = size
        if size >= 128:
            f.seek(size - 128)
            if f.read(3) == b"TAG":
                end -= 128
        start = min(start, end)
        h = hashlib.sha1()
        h.update(str(end - start).encode())
        f.seek(start)
        h.update(f.read(min(FINGERPRINT_CHUNK, end - start)))
        if end - start > 2 * FINGERPRINT_CHUNK:
            f.seek(end - FINGERPRINT_CHUNK)
            h.update(f.read(FINGERPRINT_CHUNK))
    return h.hexdigest()


def _image_mime(data: bytes) -> str:
    return "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"


def _art_ok(frame) -> bool:
    """아이폰이 읽는 형식인지: 설명 칸이 Latin-1이고 비어 있는 앞표지."""
    return int(frame.encoding) == 0 and not frame.desc


def _lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip())


def read_tags(path: Path, suffix: str | None = None) -> dict[str, str]:
    """화면 이름 → 현재 값. suffix 는 파일 형식 (기본: 파일 확장자)."""
    suffix = suffix or Path(path).suffix
    if not supports(suffix):
        raise UnsupportedTagFormatError(suffix)
    tags = _load(path)
    values = {label: _frame_text(tags, ids) for _attr, label, ids, _cls in _TEXT_FIELDS}
    values["트랙 번호"] = _frame_text(tags, ("TRCK",))
    values["디스크 번호"] = _frame_text(tags, ("TPOS",))
    return values


def apply_tags(path: Path, values: TagValues, mode: TagMode, suffix: str | None = None, *,
               art: bytes | None = None, lyrics: str | None = None,
               replace_lyrics: bool = False, clear_empty: bool = False,
               force: set[str] | frozenset[str] = frozenset()) -> list[TagChange]:
    """태그를 기록하고 바뀐 항목 목록을 돌려준다. 새 값이 비어 있으면 기존 값을 유지한다.

    suffix 는 파일 형식 (기본: 파일 확장자). 임시 이름(.part)으로 받은 파일에 쓸 때 지정한다.
    art 를 주면 기존 앨범 아트를 모두 지우고 이 이미지 하나로 바꾼다 (모드와 무관).
    lyrics 를 주면 가사가 없을 때만 넣는다. replace_lyrics 면 기존 가사도 바꾼다.
    clear_empty 면 새 값이 빈 항목의 기존 값을 지운다 (유튜브 채널명·영상 제목 같은 잘못된 태그 정리).
    force 에 든 항목(TagValues 속성 이름)은 FILL_EMPTY 에서도 기존 값을 바꾼다 (사용자가 직접 고친 칸).
    """
    path = Path(path)
    suffix = suffix or path.suffix
    if not supports(suffix):
        raise UnsupportedTagFormatError(suffix)
    tags = _load(path)
    wanted = [(attr, label, ids, cls, str(getattr(values, attr) or "")) for attr, label, ids, cls in _TEXT_FIELDS]
    wanted += [("track_number", "트랙 번호", ("TRCK",), TRCK, _pair(values.track_number, values.track_count)),
               ("disc_number", "디스크 번호", ("TPOS",), TPOS, _pair(values.disc_number, values.disc_count))]

    changes = []
    for attr, label, ids, cls, new in wanted:
        old = _frame_text(tags, ids)
        if not new and clear_empty and old and mode is TagMode.UNIFY:
            for fid in ids:
                tags.delall(fid)
            changes.append(TagChange(label, old, ""))
            continue
        if not new or new == old or (mode is TagMode.FILL_EMPTY and old and attr not in force):
            continue
        for fid in ids:
            tags.delall(fid)
        tags.add(cls(encoding=3, text=[new]))
        changes.append(TagChange(label, old, new))

    if art:
        old_art = tags.getall("APIC")
        same = len(old_art) == 1 and bytes(old_art[0].data) == art
        if not (same and _art_ok(old_art[0])):
            tags.delall("APIC")
            # 설명 칸을 Latin-1(0)로: UTF-16이면 빈 설명에도 BOM이 붙어 아이폰이 그림을 읽지 못한다
            tags.add(APIC(encoding=0, mime=_image_mime(art), type=3, desc="", data=art))
            changes.append(TagChange("앨범 아트", "있음" if old_art else "없음",
                                     "아이폰용 형식으로 다시 기록" if same else f"새 이미지 {len(art) // 1024} KB"))
    lyrics = (lyrics or "").strip()
    if lyrics:
        old_frames = tags.getall("USLT")
        old = str(old_frames[0].text).strip() if old_frames else ""
        if lyrics != old and (not old or replace_lyrics):
            tags.delall("USLT")
            tags.add(USLT(encoding=3, lang="kor", desc="", text=lyrics))
            changes.append(TagChange("가사", f"{_lines(old)}줄" if old else "", f"{_lines(lyrics)}줄"))

    needs_format_fix = mode is TagMode.UNIFY and (
        tags.version != (2, 3, 0) or _has_id3v1(path))
    if changes or needs_format_fix:
        # v1=0: ID3v1 제거, v2_version=3: v2.4 전용 프레임은 v2.3 형식으로 변환됨
        tags.save(path, v1=0, v2_version=3)
    return changes
