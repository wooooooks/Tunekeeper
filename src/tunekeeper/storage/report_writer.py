"""백업 리포트(txt)와 재생 정보(csv) 기록."""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from tunekeeper.domain.backup import BackupResult, Outcome

REPORT_DIR = "reports"
PLAY_INFO_CSV = "재생정보.csv"

_ORDER = [Outcome.FAILED, Outcome.NOT_RUN, Outcome.COPIED, Outcome.UPDATED,
          Outcome.APPLE_MUSIC, Outcome.NO_FILE, Outcome.SKIPPED]


def _local(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M") if dt else ""


def write_report(result: BackupResult, record_dir: Path) -> Path:
    folder = Path(record_dir) / REPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{result.started_at:%Y-%m-%d_%H%M%S}.txt"
    d = result.device
    lines = [
        "TuneKeeper 백업 리포트",
        f"시작: {result.started_at:%Y-%m-%d %H:%M:%S}   종료: "
        + (f"{result.finished_at:%Y-%m-%d %H:%M:%S}" if result.finished_at else "-"),
        f"기기: {d.name} / {d.product_type} / iOS {d.ios_version}",
        f"백업 폴더: {result.backup_dir}",
        f"태그 방식: {result.tag_mode.value}",
    ]
    if result.stopped_reason:
        lines.append(f"※ 중간에 멈춤: {result.stopped_reason}")
    lines.append("요약: " + " / ".join(f"{o.value} {result.count(o)}" for o in _ORDER if result.count(o)))

    for outcome in _ORDER:
        items = [r for r in result.results if r.outcome is outcome]
        if not items or outcome is Outcome.SKIPPED:
            continue   # 이미 백업된 곡은 개수만 남긴다
        lines += ["", f"[{outcome.value}] {len(items)}곡"]
        for r in items:
            t = r.track
            lines.append(f"- {t.artist} - {t.title}" + (f"  →  {r.rel_path}" if r.rel_path else ""))
            if r.moved_from:
                lines.append(f"    이동: {r.moved_from}")
            if r.message:
                lines.append(f"    사유: {r.message}")
            for change in r.tag_changes:
                lines.append(f"    태그 {change}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return path


def write_play_info(result: BackupResult, record_dir: Path) -> Path:
    """엑셀에서 한글이 깨지지 않도록 UTF-8 BOM 으로 저장한다."""
    path = Path(record_dir) / PLAY_INFO_CSV
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["곡명", "아티스트", "앨범", "앨범 아티스트", "재생 횟수", "별점(0~5)",
                    "추가일", "마지막 재생일", "상태", "백업 파일"])
        for r in result.results:
            t = r.track
            stars = round(t.rating / 20) if t.rating else ""
            w.writerow([t.title, t.artist, t.album, t.album_artist, t.play_count, stars,
                        _local(t.date_added), _local(t.date_played), r.outcome.value, r.rel_path])
    return path
