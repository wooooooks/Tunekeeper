"""도메인 모델. 다른 계층을 참조하지 않는다."""
from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DeviceInfo:
    udid: str
    name: str
    product_type: str
    ios_version: str


class Availability(enum.Enum):
    """곡을 백업할 수 있는지 여부."""
    AVAILABLE = "백업 가능"
    APPLE_MUSIC = "Apple Music – 기기에 파일 없음"
    NO_FILE = "기기에 파일 없음"


@dataclass(frozen=True)
class Track:
    pid: int
    title: str
    artist: str
    album: str
    album_artist: str
    genre: str
    year: int | None
    track_number: int | None
    track_count: int | None
    disc_number: int | None
    disc_count: int | None
    duration_ms: int | None
    file_size: int
    device_path: str | None          # 예: /iTunes_Control/Music/F46/UHHF.mp3
    availability: Availability
    play_count: int = 0
    rating: int | None = None        # 0~100 (별 1개 = 20)
    date_added: datetime | None = None
    date_played: datetime | None = None

    @property
    def is_backupable(self) -> bool:
        return self.availability is Availability.AVAILABLE

    @property
    def missing_fields(self) -> list[str]:
        """태그에 넣을 핵심 항목 중 DB에도 비어 있는 것."""
        checks = {
            "곡명": self.title, "아티스트": self.artist, "앨범": self.album,
            "연도": self.year, "장르": self.genre, "트랙 번호": self.track_number,
        }
        return [name for name, value in checks.items() if not value]
