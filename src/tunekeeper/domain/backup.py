"""백업 결과 모델."""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime

from tunekeeper.domain.models import DeviceInfo, Track
from tunekeeper.domain.tags import TagChange, TagMode


class Outcome(enum.Enum):
    COPIED = "새로 받음"
    UPDATED = "정보 변경 반영"
    SKIPPED = "이미 백업됨"
    APPLE_MUSIC = "Apple Music (백업 불가)"
    NO_FILE = "기기에 파일 없음"
    FAILED = "실패"
    NOT_RUN = "취소/중단으로 처리 안 됨"


@dataclass
class TrackResult:
    track: Track
    outcome: Outcome
    rel_path: str = ""
    message: str = ""
    tag_changes: list[TagChange] = field(default_factory=list)
    moved_from: str = ""


@dataclass
class BackupResult:
    device: DeviceInfo
    backup_dir: str
    record_dir: str
    tag_mode: TagMode
    started_at: datetime
    finished_at: datetime | None = None
    results: list[TrackResult] = field(default_factory=list)
    stopped_reason: str = ""          # 취소/연결 끊김 등으로 중간에 멈춘 경우
    report_path: str = ""
    play_info_path: str = ""
    relinked: int = 0                 # 아이폰에 다시 넣어 번호가 바뀐 곡을 기존 백업과 연결한 수

    def count(self, outcome: Outcome) -> int:
        return sum(r.outcome is outcome for r in self.results)


@dataclass(frozen=True)
class BackupProgress:
    index: int               # 현재 곡 순번 (1부터)
    total: int
    track: Track
    bytes_done: int          # 이번 백업 전체에서 받은 바이트
    bytes_total: int


class PlanStatus(enum.Enum):
    """백업 전에 목록에 보여 줄 곡 상태."""
    NEW = "새 곡"
    CHANGED = "정보 변경"
    BACKED_UP = "백업됨"
    APPLE_MUSIC = "Apple Music"
    NO_FILE = "기기에 파일 없음"

    @property
    def selectable(self) -> bool:
        return self in (PlanStatus.NEW, PlanStatus.CHANGED, PlanStatus.BACKED_UP)
