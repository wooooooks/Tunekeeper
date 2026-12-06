"""유스케이스: 설정 불러오기/저장, 설정 → 백업 옵션 변환."""
from __future__ import annotations

import os
from pathlib import Path

from tunekeeper.app.backup_service import BackupOptions
from tunekeeper.domain.settings import AppSettings
from tunekeeper.storage import settings_store

APP_NAME = "TuneKeeper"


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / APP_NAME


def undo_dir() -> Path:
    """정보 채우기 되돌리기 기록 위치."""
    return app_data_dir() / "undo"


def settings_path() -> Path:
    return app_data_dir() / "config.json"


def load_settings(path: Path | None = None) -> AppSettings:
    return settings_store.load(path or settings_path())


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    settings_store.save(path or settings_path(), settings)


def to_options(settings: AppSettings) -> BackupOptions:
    return BackupOptions(backup_dir=Path(settings.backup_dir),
                         record_dir=Path(settings.record_dir) if settings.record_dir else None,
                         tag_mode=settings.tag_mode)
