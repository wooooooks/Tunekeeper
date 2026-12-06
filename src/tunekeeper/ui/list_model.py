"""곡 목록 표시 규칙 (tkinter 와 무관한 순수 함수)."""
from __future__ import annotations

from tunekeeper.domain.backup import PlanStatus
from tunekeeper.domain.models import Track

# 상단 필터 버튼: (이름, 보여 줄 상태 집합 — None 이면 전체)
FILTERS: list[tuple[str, frozenset[PlanStatus] | None]] = [
    ("전체", None),
    ("새 곡", frozenset({PlanStatus.NEW})),
    ("정보 변경", frozenset({PlanStatus.CHANGED})),
    ("백업됨", frozenset({PlanStatus.BACKED_UP})),
]

_STATUS_ORDER = {PlanStatus.NEW: 0, PlanStatus.CHANGED: 1, PlanStatus.BACKED_UP: 2,
                 PlanStatus.APPLE_MUSIC: 3, PlanStatus.NO_FILE: 4}

SORT_KEYS = ("title", "artist", "album", "status", "size")


def human_size(n: int) -> str:
    if n >= 1024**3:
        return f"{n / 1024**3:.2f} GB"
    if n >= 1024**2:
        return f"{n / 1024**2:.1f} MB"
    return f"{n / 1024:.0f} KB"


def filter_labels(statuses: dict[int, PlanStatus]) -> list[str]:
    """필터 버튼 글자 (개수 포함). 예: '새 곡 12'"""
    labels = []
    for name, wanted in FILTERS:
        n = len(statuses) if wanted is None else sum(s in wanted for s in statuses.values())
        labels.append(f"{name} {n}")
    return labels


def visible_tracks(tracks: list[Track], statuses: dict[int, PlanStatus], query: str = "",
                   status_filter: frozenset[PlanStatus] | None = None) -> list[Track]:
    words = query.lower().split()
    out = []
    for t in tracks:
        if status_filter is not None and statuses.get(t.pid) not in status_filter:
            continue
        hay = f"{t.title} {t.artist} {t.album} {t.album_artist}".lower()
        if all(w in hay for w in words):
            out.append(t)
    return out


def sort_tracks(tracks: list[Track], statuses: dict[int, PlanStatus], key: str | None,
                descending: bool = False) -> list[Track]:
    """key 가 None 이면 원래 순서(앨범 아티스트/앨범/트랙 순)를 유지한다."""
    if key is None:
        return list(tracks)
    funcs = {
        "title": lambda t: t.title.lower(),
        "artist": lambda t: t.artist.lower(),
        "album": lambda t: t.album.lower(),
        "status": lambda t: _STATUS_ORDER.get(statuses.get(t.pid), 9),
        "size": lambda t: t.file_size if t.is_backupable else -1,
    }
    return sorted(tracks, key=funcs[key], reverse=descending)


def size_text(t: Track) -> str:
    return human_size(t.file_size) if t.is_backupable else "—"


def selection_summary(tracks: list[Track], statuses: dict[int, PlanStatus], checked: set[int]) -> tuple[int, int]:
    """(선택 곡 수, 새로 받을 용량). 이미 백업된 곡/정보 변경 곡은 다시 받지 않으므로 용량에서 뺀다."""
    chosen = [t for t in tracks if t.pid in checked and statuses.get(t.pid, PlanStatus.NO_FILE).selectable]
    download = sum(t.file_size for t in chosen if statuses[t.pid] is PlanStatus.NEW)
    return len(chosen), download
