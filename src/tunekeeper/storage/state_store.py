"""백업 이력 저장소 (기록 폴더/state.db)."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

STATE_DB = "state.db"


@dataclass(frozen=True)
class BackupRecord:
    pid: int
    device_size: int     # 기기 원본 크기 (태그 기록 후 백업 파일 크기와는 다를 수 있다)
    rel_path: str        # 백업 폴더 기준 상대 경로
    fingerprint: str     # 태그 요약값
    backed_up_at: str


class StateStore:
    def __init__(self, record_dir: Path):
        Path(record_dir).mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(Path(record_dir) / STATE_DB)
        self._con.execute("""create table if not exists backups (
            pid integer primary key, device_size integer not null, rel_path text not null,
            fingerprint text not null, backed_up_at text not null)""")
        self._con.commit()

    def get(self, pid: int) -> BackupRecord | None:
        row = self._con.execute("select * from backups where pid = ?", (pid,)).fetchone()
        return BackupRecord(*row) if row else None

    def owner_of(self, rel_path: str) -> int | None:
        row = self._con.execute("select pid from backups where lower(rel_path) = lower(?)",
                                (rel_path,)).fetchone()
        return row[0] if row else None

    def save(self, pid: int, device_size: int, rel_path: str, fingerprint: str) -> None:
        self._con.execute("insert or replace into backups values (?, ?, ?, ?, ?)",
                          (pid, device_size, rel_path, fingerprint, datetime.now().isoformat(timespec="seconds")))
        self._con.commit()   # 곡마다 커밋: 중간에 끊겨도 받은 곡까지는 이력이 남는다

    def relink(self, old_pid: int, new_pid: int, device_size: int) -> None:
        """아이폰에 다시 넣어 번호가 바뀐 곡: 기존 백업 기록을 새 번호로 옮긴다."""
        self._con.execute("update backups set pid = ?, device_size = ? where pid = ?",
                          (new_pid, device_size, old_pid))
        self._con.commit()

    def all(self) -> list[BackupRecord]:
        return [BackupRecord(*r) for r in self._con.execute("select * from backups")]

    def close(self) -> None:
        self._con.close()
