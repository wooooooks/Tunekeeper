"""폴더의 곡을 PC 아이튠즈 보관함에 넣고 가사를 읽게 한다 (파일은 바꾸지 않는다).

아이폰으로 옮기는 일은 사용자가 아이튠즈에서 직접 끌어다 넣는다. 동기화는 하지 않는다.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Protocol

from tunekeeper.app.fill_service import RECORD_DIRNAME
from tunekeeper.domain.errors import ItunesError
from tunekeeper.storage import tagging


class ItunesRunner(Protocol):
    def run(self, paths: list[Path], cancel: threading.Event | None = None) -> Iterator[dict]: ...


@dataclass
class ItunesResult:
    total: int = 0
    added: int = 0
    existing: int = 0
    with_lyrics: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False

    @property
    def done(self) -> int:
        return self.added + self.existing


def music_files(folder: Path) -> list[Path]:
    """폴더(하위 포함)의 MP3. 기록 폴더(.tunekeeper)는 뺀다."""
    folder = Path(folder)
    return sorted((p.resolve() for p in folder.rglob("*")
                   if p.is_file() and tagging.supports(p.suffix) and RECORD_DIRNAME not in p.parts),
                  key=lambda p: str(p).lower())


def add_to_itunes(folder: Path, runner: ItunesRunner | None = None, *,
                  cancel: threading.Event | None = None,
                  on_progress: Callable[[int, int, str], None] | None = None) -> ItunesResult:
    files = music_files(folder)
    result = ItunesResult(total=len(files))
    if not files:
        return result
    if runner is None:
        from tunekeeper.desktop.itunes_com import PowerShellItunes
        runner = PowerShellItunes()
    names = {str(p).lower(): p.name for p in files}
    n = 0
    ended = False
    for ev in runner.run(files, cancel):
        kind = ev.get("type")
        if kind == "fatal":
            raise ItunesError(str(ev.get("error", "")))
        if kind == "end":
            ended = True
        if kind != "item":
            continue
        n += 1
        path = str(ev.get("path", ""))
        name = names.get(path.lower(), Path(path).name)
        if ev.get("error"):
            result.failed.append((name, str(ev["error"])))
        else:
            if ev.get("added"):
                result.added += 1
            else:
                result.existing += 1
            if int(ev.get("lyrics") or 0) > 0:
                result.with_lyrics += 1
        if on_progress:
            on_progress(n, len(files), name)
    if not ended:
        if cancel is not None and cancel.is_set():
            result.cancelled = True
        elif n < len(files):
            raise ItunesError("아이튠즈 작업이 중간에 끝났습니다")
    return result
