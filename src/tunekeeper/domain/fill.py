"""'정보 채우기' 도메인: 검색 후보, 상태, 파일명 분석, 후보 판정, 가사 선택.

인터넷이나 파일을 다루지 않는 순수 로직만 둔다.
"""
from __future__ import annotations

import enum
import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol

from tunekeeper.domain.tags import TagValues


class FillStatus(enum.Enum):
    PENDING = "찾기 전"
    AUTO = "자동 선택"
    REVIEW = "확인 필요"
    CONFIRMED = "확인됨"
    NOT_FOUND = "찾지 못함"
    ERROR = "오류"
    SAVED = "저장됨"


@dataclass(frozen=True)
class Candidate:
    """검색 소스가 돌려준 곡 후보 (앨범명 꼬리표 정리까지 끝난 값)."""
    title: str
    artist: str
    album: str = ""
    album_artist: str = ""      # 모음집이면 "Various Artists" 등, 없으면 빈 값
    year: int | None = None
    track_number: int | None = None
    track_count: int | None = None
    disc_number: int | None = None
    disc_count: int | None = None
    genre: str = ""
    artwork_url: str = ""


@dataclass(frozen=True)
class LyricsHit:
    title: str
    artist: str
    text: str
    instrumental: bool = False


class MetadataSource(Protocol):
    def search(self, term: str, limit: int = 10) -> list[Candidate]: ...
    def artwork(self, url: str) -> bytes: ...
    def preview(self, url: str, size: int) -> bytes: ...   # 화면 미리보기용 PNG


class LyricsSource(Protocol):
    def search(self, title: str, artist: str) -> list[LyricsHit]: ...


@dataclass(frozen=True)
class Judgement:
    status: FillStatus
    index: int | None               # 고른 후보 (없으면 None)
    reason: str = ""
    swapped: bool = False            # 파일명의 아티스트/곡명이 뒤바뀌어 있었음
    from_combined: bool = False      # 파일명 전체에서 아티스트와 곡명을 찾아냄 (내 값이 불확실했음)


# ---------------------------------------------------------------- 문자열 도우미

def norm(text: str) -> str:
    """비교용: 전각/반각 통일, 소문자, 문자·숫자만 남김."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in text if ch.isalnum())


def has_hangul(text: str) -> bool:
    return any("가" <= ch <= "힣" or "ㄱ" <= ch <= "ㆎ" for ch in text or "")


def has_latin(text: str) -> bool:
    return any("a" <= ch.lower() <= "z" for ch in text or "")


# ---------------------------------------------------------------- 파일명 분석

_JUNK_WORDS = (r"가사|lyrics?|lyric\s*video|m\s*[/_]?\s*v|mv|official(\s+(music\s+)?(video|audio|mv))?|"
               r"audio|video|visuali[sz]er|뮤직\s*비디오|듣기|고음질|full\s*ver(sion)?|hd|4k|1080p|720p|"
               r"color\s*coded|han/rom/eng|eng\s*sub")
_BRACKET = re.compile(r"\[[^\]]*\]|【[^】]*】")
_PAREN_JUNK = re.compile(r"\((?:[^)]*?\b)?(?:" + _JUNK_WORDS + r")\b[^)]*\)", re.I)
_TRAIL_JUNK = re.compile(r"(?:[\s\-_|]+(?:" + _JUNK_WORDS + r"))+\s*$", re.I)
_QUOTED = re.compile(r"[‘'\"“「『]([^’'\"”」』]+)[’'\"”」』]")
_DUAL = re.compile(r"^(.+?)\s*\(([^)]+)\)$")   # 아이유(IU)


def _clean_artist(text: str) -> str:
    text = text.strip(" -_|·")
    m = _DUAL.match(text)
    if m:   # "아이유(IU)" → "아이유"
        return m.group(1).strip()
    words = text.split()
    if len(words) >= 2:   # "aespa 에스파" → "aespa" (같은 이름을 두 문자로 쓴 경우)
        latin = [w for w in words if has_latin(w) and not has_hangul(w)]
        hangul = [w for w in words if has_hangul(w) and not has_latin(w)]
        if latin and hangul and len(latin) + len(hangul) == len(words) and words[0] in latin + hangul:
            first_group = latin if words[0] in latin else hangul
            if words[:len(first_group)] == first_group:
                return " ".join(first_group)
    return text


def guess_from_filename(stem: str) -> tuple[str, str]:
    """파일명(확장자 제외)에서 (아티스트, 곡명)을 추정한다. 모르면 아티스트는 빈 값."""
    s = stem.replace("_", " ") if " " not in stem else stem
    s = _BRACKET.sub(" ", s)
    s = _PAREN_JUNK.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _TRAIL_JUNK.sub("", s).strip()

    q = _QUOTED.search(s)
    if q:   # BLACKPINK - 'Shut Down' M V
        title = q.group(1).strip()
        artist = _clean_artist(_TRAIL_JUNK.sub("", s[:q.start()]).strip())
        return artist, title
    for sep in (" - ", " – ", " — ", " _ ", " | ", "-"):
        if sep in s:
            left, right = s.split(sep, 1)
            if left.strip() and right.strip():
                return _clean_artist(left), right.strip(" -")
    return "", s


# ---------------------------------------------------------------- 후보 판정

_VARIANT = re.compile(r"\b(inst\.?|instrumental|karaoke|mr|remix|acoustic|live|piano|cover|sped up|slowed)\b|"
                      r"라이브|피아노|커버|반주", re.I)


def _same(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    return bool(na and nb) and (na == nb or na in nb or nb in na)


def _is_variant(c: Candidate, mine_title: str) -> bool:
    return bool(_VARIANT.search(c.title)) and not _VARIANT.search(mine_title or "")


def judge(title: str, artist: str, cands: list[Candidate]) -> Judgement:
    """내 곡명/아티스트와 후보들을 비교해 상태와 고를 후보를 정한다."""
    if not cands:
        return Judgement(FillStatus.NOT_FOUND, None, "검색 결과가 없습니다. 직접 검색해 보세요.")

    for i, c in enumerate(cands):
        if _same(title, c.title) and _same(artist, c.artist):
            return Judgement(FillStatus.AUTO, i)
    for i, c in enumerate(cands):   # 파일명이 '곡명 - 아티스트' 순서였던 경우
        if artist and _same(artist, c.title) and _same(title, c.artist):
            return Judgement(FillStatus.AUTO, i, "파일명의 곡명과 아티스트 순서를 바로잡았습니다.", swapped=True)
    whole = norm(f"{artist} {title}")
    for i, c in enumerate(cands):   # '아티스트 곡명' 이 구분 없이 붙어 있던 경우
        if not artist and norm(c.title) and norm(c.artist) and norm(c.title) in whole and norm(c.artist) in whole:
            return Judgement(FillStatus.AUTO, i, "파일명에서 아티스트와 곡명을 찾았습니다.", from_combined=True)

    index = next((i for i, c in enumerate(cands) if not _is_variant(c, title)), 0)
    c = cands[index]
    if not title:
        reason = "곡명을 알 수 없어 검색 결과로 채웠습니다."
    elif has_hangul(title) and not has_hangul(c.title):
        reason = f"검색 결과의 곡명이 영어({c.title})라서 같은 곡인지 글자로 확인할 수 없습니다."
    elif artist and has_hangul(artist) and not has_hangul(c.artist) and _same(title, c.title):
        reason = f"검색 결과의 아티스트가 영어({c.artist})라서 같은 가수인지 확인이 필요합니다."
    elif not _same(title, c.title):
        reason = f"곡명이 정확히 일치하지 않습니다 ({c.title})."
    else:
        reason = f"아티스트가 다릅니다 ({c.artist})."
    return Judgement(FillStatus.REVIEW, index, reason)


def compose(title: str, artist: str, cand: Candidate | None, keep_mine: bool) -> TagValues:
    """적용할 값을 만든다. keep_mine 이면 곡명·아티스트·앨범 아티스트는 내 값을 우선한다."""
    if cand is None:
        return TagValues(title=title, artist=artist, album_artist=artist)
    if keep_mine:
        t, a = title or cand.title, artist or cand.artist
        album_artist = cand.album_artist if cand.album_artist and not _same(cand.album_artist, cand.artist) else a
    else:
        t, a = cand.title, cand.artist
        album_artist = cand.album_artist or cand.artist
    return TagValues(title=t, artist=a, album=cand.album, album_artist=album_artist,
                     track_number=cand.track_number, track_count=cand.track_count,
                     disc_number=cand.disc_number, disc_count=cand.disc_count,
                     year=cand.year, genre=cand.genre)


# ---------------------------------------------------------------- 가사

def pick_lyrics(hits: list[LyricsHit], artists: list[str]) -> LyricsHit | None:
    """가사가 들어 있는 결과 중 아티스트가 맞는 것을 우선 고른다."""
    usable = [h for h in hits if h.text.strip() and not h.instrumental]
    for h in usable:
        if any(_same(a, h.artist) for a in artists if a):
            return h
    return usable[0] if usable else None


def line_count(text: str) -> int:
    return sum(1 for line in (text or "").splitlines() if line.strip())



# ---------------------------------------------------------------- 가사 DB로 같은 곡 확인

def lyrics_link(mine_title: str, cand: Candidate, hits: list[LyricsHit]) -> bool:
    """가사 DB 결과 제목이 내 곡명과 후보 곡명을 함께 담고 있으면 같은 곡.

    예: "Through the Night (밤편지)" / "IU (아이유)" → 밤편지 = Through the Night
    """
    nm, nc = norm(mine_title), norm(cand.title)
    if not nm or not nc:
        return False
    return any(nm in norm(h.title) and nc in norm(h.title) and _same(cand.artist, h.artist) for h in hits)


def _lyrics_key(text: str) -> str:
    return norm(text)[:80]


def same_lyrics(a: list[LyricsHit], b: list[LyricsHit]) -> bool:
    """두 검색 결과에 가사 첫 부분이 같은 곡이 있으면 같은 곡 (곡명 표기가 달라도)."""
    keys = {_lyrics_key(h.text) for h in a if len(_lyrics_key(h.text)) >= 30}
    return any(_lyrics_key(h.text) in keys for h in b if len(_lyrics_key(h.text)) >= 30)


def artist_alias(mine_artist: str, cand_artist: str, hits: list[LyricsHit]) -> bool:
    """내 아티스트와 후보 아티스트가 같은 사람인지 (같은 표기이거나 "IU (아이유)" 같은 결과가 있음)."""
    if _same(mine_artist, cand_artist):
        return True
    return any(_same(mine_artist, h.artist) and _same(cand_artist, h.artist) for h in hits)
