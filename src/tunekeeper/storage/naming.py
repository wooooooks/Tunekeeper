"""백업 파일 경로 규칙: 앨범 아티스트/앨범/아티스트 - 곡명.확장자"""
from __future__ import annotations

import re
from pathlib import Path, PurePath

from tunekeeper.domain.tags import TagValues

UNKNOWN_ARTIST = "알 수 없는 아티스트"
UNKNOWN_ALBUM = "알 수 없는 앨범"
MAX_COMPONENT = 80   # Windows 경로 길이(260자) 제한을 넘지 않도록 폴더/파일 이름 길이를 제한

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(text: str, fallback: str, max_len: int = MAX_COMPONENT) -> str:
    """Windows 파일/폴더 이름으로 쓸 수 있게 정리한다."""
    name = _INVALID.sub("_", text or "")
    name = re.sub(r"\s+", " ", name).strip()
    name = name[:max_len].rstrip(" .")
    if not name or set(name) <= {"_", "."}:
        name = fallback
    if name.split(".")[0].upper() in _RESERVED:
        name += "_"
    return name


def relative_path(tags: TagValues, suffix: str, fallback_stem: str = "") -> PurePath:
    folder_artist = safe_name(tags.album_artist or tags.artist, UNKNOWN_ARTIST)
    album = safe_name(tags.album, UNKNOWN_ALBUM)
    title = tags.title or fallback_stem or "제목 없음"
    stem = f"{tags.artist} - {title}" if tags.artist else title
    return PurePath(folder_artist, album, safe_name(stem, "제목 없음") + suffix.lower())


def numbered(path: Path, n: int) -> Path:
    return path if n <= 1 else path.with_name(f"{path.stem} ({n}){path.suffix}")


def flat_stem(artist: str, title: str, fallback: str) -> str:
    """같은 폴더 안에서 쓸 파일 이름(확장자 제외): 아티스트 - 곡명"""
    stem = f"{artist} - {title}" if artist and title else (title or "")
    return safe_name(stem, fallback)


def rename_in_folder(path: Path, stem: str) -> Path:
    """같은 폴더 안에서 이름만 바꾼다. 같은 이름이 있으면 (2), (3)… 을 붙인다. 바뀐 경로를 돌려준다."""
    path = Path(path)
    target = path.with_name(stem + path.suffix.lower())
    if target.name.lower() == path.name.lower():
        if target.name != path.name:          # 대소문자만 다르면 그대로 이름 변경
            path.rename(target)
        return target
    n = 1
    while numbered(target, n).exists():
        n += 1
    final = numbered(target, n)
    path.rename(final)
    return final
