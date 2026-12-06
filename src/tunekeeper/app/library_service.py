"""유스케이스: 연결된 아이폰의 음악 목록 읽기."""
from __future__ import annotations

import collections
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from tunekeeper.device.session import DeviceSession
from tunekeeper.device.transport import Connector, tcp_usbmux_connector
from tunekeeper.domain.errors import LibraryReadError
from tunekeeper.domain.models import Availability, DeviceInfo, Track
from tunekeeper.library.media_db import DB_FILES, DB_NAME, DEVICE_DB_DIR, load_tracks


@dataclass(frozen=True)
class LibrarySummary:
    total: int
    by_availability: dict[Availability, int]
    backupable_bytes: int
    missing_fields: dict[str, int] = field(default_factory=dict)  # 백업 가능 곡 중 항목별 빈 개수


@dataclass(frozen=True)
class LibraryScan:
    device: DeviceInfo
    tracks: list[Track]

    @property
    def summary(self) -> LibrarySummary:
        return summarize(self.tracks)


def summarize(tracks: list[Track]) -> LibrarySummary:
    by_avail = collections.Counter(t.availability for t in tracks)
    backupable = [t for t in tracks if t.is_backupable]
    missing = collections.Counter(name for t in backupable for name in t.missing_fields)
    return LibrarySummary(
        total=len(tracks),
        by_availability={a: by_avail.get(a, 0) for a in Availability},
        backupable_bytes=sum(t.file_size for t in backupable),
        missing_fields=dict(missing),
    )


def read_library(session: DeviceSession) -> list[Track]:
    """열린 세션에서 음악 DB 사본을 임시 폴더로 받아 읽는다. 사본은 읽은 뒤 바로 지운다."""
    afc = session.afc
    with tempfile.TemporaryDirectory(prefix="tunekeeper_db_") as td:
        for name in DB_FILES:
            remote = f"{DEVICE_DB_DIR}/{name}"
            if name != DB_NAME and not afc.exists(remote):
                continue  # -wal/-shm 은 없을 수도 있다
            with open(Path(td, name), "wb") as f:
                afc.copy_to(remote, f)
        if not Path(td, DB_NAME).stat().st_size:
            raise LibraryReadError("기기의 음악 DB가 비어 있습니다.")
        return load_tracks(Path(td, DB_NAME))


def scan_device(udid: str | None = None, connector: Connector = tcp_usbmux_connector) -> LibraryScan:
    with DeviceSession(udid, connector) as session:
        return LibraryScan(device=session.info, tracks=read_library(session))
