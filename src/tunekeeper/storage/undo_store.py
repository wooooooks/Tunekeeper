"""정보 채우기 되돌리기 기록.

저장 회차마다 폴더 하나(undo/YYYY-MM-DD_HHMMSS)를 만들고, 곡마다 원래 태그 전체(아트·가사 포함)를
작은 파일로 떼어 보관한다. manifest.json 에 원래 경로/바뀐 경로를 적어 두고, 곡을 하나 저장할
때마다 바로 갱신해서 중간에 프로그램이 꺼져도 그때까지 저장한 곡은 되돌릴 수 있다.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from mutagen.id3 import ID3, ID3NoHeaderError
from mutagen.id3 import delete as delete_id3

MANIFEST = "manifest.json"


@dataclass
class UndoEntry:
    original: str            # 저장 전 파일 경로
    current: str             # 저장(이름 변경) 뒤 파일 경로
    tag_file: str            # 보관한 원래 태그 파일 이름 (태그가 없었으면 "")
    v2_version: int = 3
    had_v1: bool = False
    restored: bool = False   # 이미 되돌린 곡 (다시 되돌리지 않는다)


def _has_v1(path: Path) -> bool:
    with open(path, "rb") as f:
        f.seek(0, 2)
        if f.tell() < 128:
            return False
        f.seek(-128, 2)
        return f.read(3) == b"TAG"


class UndoRecord:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.entries: list[UndoEntry] = []
        mf = self.folder / MANIFEST
        if mf.exists():
            data = json.loads(mf.read_text(encoding="utf-8"))
            known = set(UndoEntry.__dataclass_fields__)
            self.entries = [UndoEntry(**{k: v for k, v in e.items() if k in known})
                            for e in data.get("entries", [])]

    @property
    def remaining(self) -> int:
        """아직 되돌리지 않은 곡 수."""
        return sum(not e.restored for e in self.entries)

    @classmethod
    def create(cls, root: Path, now: datetime | None = None) -> "UndoRecord":
        stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
        folder, n = Path(root) / stamp, 1
        while folder.exists():
            n += 1
            folder = Path(root) / f"{stamp}_{n}"
        folder.mkdir(parents=True)
        return cls(folder)

    def snapshot(self, path: Path) -> UndoEntry:
        """파일을 고치기 전에 원래 태그를 보관한다."""
        path = Path(path)
        entry = UndoEntry(original=str(path), current=str(path), tag_file="", had_v1=_has_v1(path))
        try:
            tags = ID3(path, translate=False)
        except ID3NoHeaderError:
            tags = None
        if tags is not None:
            entry.v2_version = 4 if tags.version[1] >= 4 else 3
            entry.tag_file = f"{len(self.entries) + 1:04d}.id3"
            target = self.folder / entry.tag_file
            target.write_bytes(b"")
            tags.save(target, v1=0, v2_version=entry.v2_version)
        return entry

    def commit(self, entry: UndoEntry, current: Path) -> None:
        """파일 저장이 끝난 뒤 기록에 확정한다."""
        entry.current = str(current)
        self.entries.append(entry)
        self._write()

    def commit_rename(self, entry: UndoEntry, current: Path) -> None:
        """확정한 곡의 파일 이름이 바뀌었을 때."""
        entry.current = str(current)
        self._write()

    def discard(self, entry: UndoEntry) -> None:
        """저장이 실패해 원본이 그대로일 때 보관했던 태그를 지운다."""
        if entry.tag_file:
            (self.folder / entry.tag_file).unlink(missing_ok=True)

    def _write(self) -> None:
        tmp = self.folder / (MANIFEST + ".tmp")
        tmp.write_text(json.dumps({"entries": [asdict(e) for e in self.entries]}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.folder / MANIFEST)

    def restore(self, indexes: list[int] | None = None) -> tuple[int, list[str]]:
        """곡을 원래대로 돌린다. indexes 가 없으면 아직 안 되돌린 곡 전부. (복구한 곡 수, 실패 메시지 목록)

        되돌린 곡은 기록에 restored 로 남겨 두 번 덮어쓰지 않는다. 실패한 곡은 그대로 남는다.
        """
        done, errors = 0, []
        picked = set(range(len(self.entries)) if indexes is None else indexes)
        for i in sorted(picked, reverse=True):
            if not (0 <= i < len(self.entries)) or self.entries[i].restored:
                continue
            e = self.entries[i]
            try:
                cur, orig = Path(e.current), Path(e.original)
                if not cur.exists():
                    raise FileNotFoundError(f"파일이 없습니다: {cur}")
                if cur != orig:
                    if orig.exists() and orig.resolve() != cur.resolve():
                        raise FileExistsError(f"원래 이름의 파일이 이미 있습니다: {orig}")
                    cur.rename(orig)
                if e.tag_file:
                    tags = ID3(self.folder / e.tag_file, translate=False)
                    tags.save(orig, v1=2 if e.had_v1 else 0, v2_version=e.v2_version)
                else:
                    delete_id3(orig)
                e.restored, e.current = True, str(orig)
                done += 1
            except Exception as ex:  # noqa: BLE001 - 곡마다 계속 진행
                errors.append(f"{Path(e.original).name}: {ex}")
        if done:
            self._write()
        return done, errors


def list_records(root: Path) -> list[Path]:
    root = Path(root)
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if (p / MANIFEST).exists()), reverse=True)


def purge_old(root: Path, days: float, now: datetime | None = None) -> int:
    """만든 지 days 일이 지난 기록을 지운다. 지운 기록 수."""
    import shutil
    from datetime import timedelta
    limit = (now or datetime.now()) - timedelta(days=days)
    n = 0
    for rec in list_records(root):
        try:
            made = datetime.strptime(rec.name[:17], "%Y-%m-%d_%H%M%S")
        except ValueError:
            continue                                  # 이름 형식이 다르면 건드리지 않는다
        if made < limit:
            shutil.rmtree(rec, ignore_errors=True)
            n += 1
    return n


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def later_records(root: Path, record: Path, entry: UndoEntry) -> list[Path]:
    """이 곡을 이 기록 뒤에 다시 저장한 기록들 (최신 순). 되돌리면 그 변경도 사라진다."""
    key, name, out = _key(entry.current), Path(record).name, []
    for rec in list_records(root):
        if rec.name <= name:
            continue
        if any(not e.restored and _key(e.original) == key for e in UndoRecord(rec).entries):
            out.append(rec)
    return out
