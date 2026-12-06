"""설정 파일(JSON) 읽기/쓰기. 파일이 없거나 깨져 있으면 기본값을 쓴다."""
from __future__ import annotations

import json
from pathlib import Path

from tunekeeper.domain.settings import AppSettings
from tunekeeper.domain.tags import TagMode


def load(path: Path) -> AppSettings:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        d = AppSettings()
        return AppSettings(backup_dir=str(data.get("backup_dir", "")),
                           record_dir=str(data.get("record_dir", "")),
                           tag_mode=TagMode[data.get("tag_mode", TagMode.UNIFY.name)],
                           fill_dir=str(data.get("fill_dir", "")),
                           fill_rename=bool(data.get("fill_rename", d.fill_rename)),
                           fill_lyrics=bool(data.get("fill_lyrics", d.fill_lyrics)),
                           fill_keep_mine=bool(data.get("fill_keep_mine", d.fill_keep_mine)),
                           fill_auto_find=bool(data.get("fill_auto_find", d.fill_auto_find)))
    except (OSError, ValueError, KeyError, AttributeError):
        return AppSettings()


def save(path: Path, settings: AppSettings) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data = {"backup_dir": settings.backup_dir, "record_dir": settings.record_dir,
            "tag_mode": settings.tag_mode.name, "fill_dir": settings.fill_dir,
            "fill_rename": settings.fill_rename, "fill_lyrics": settings.fill_lyrics,
            "fill_keep_mine": settings.fill_keep_mine, "fill_auto_find": settings.fill_auto_find}
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    tmp.replace(path)
