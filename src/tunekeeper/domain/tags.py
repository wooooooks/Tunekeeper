"""곡 정보 태그 값. 백업과 이후 '새 음원 정보 채우기' 기능이 함께 쓴다."""
from __future__ import annotations

import enum
import hashlib
import json
from dataclasses import asdict, dataclass

from tunekeeper.domain.models import Track


class TagMode(enum.Enum):
    UNIFY = "DB 기준 통일"
    FILL_EMPTY = "빈 항목만 채우기"


@dataclass(frozen=True)
class TagValues:
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    track_number: int | None = None
    track_count: int | None = None
    disc_number: int | None = None
    disc_count: int | None = None
    year: int | None = None
    genre: str = ""

    @classmethod
    def from_track(cls, t: Track) -> "TagValues":
        return cls(title=t.title, artist=t.artist, album=t.album, album_artist=t.album_artist,
                   track_number=t.track_number, track_count=t.track_count,
                   disc_number=t.disc_number, disc_count=t.disc_count, year=t.year, genre=t.genre)

    def fingerprint(self, mode: TagMode) -> str:
        """태그 내용 요약값. 이전 백업과 비교해 정보가 바뀌었는지 판단한다."""
        raw = json.dumps({"mode": mode.name, **asdict(self)}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TagChange:
    field: str      # 화면 표시용 이름 (예: "곡명")
    old: str
    new: str

    def __str__(self) -> str:
        return f"{self.field}: '{self.old}' → '{self.new}'"
