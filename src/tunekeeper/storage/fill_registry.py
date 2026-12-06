"""정보 채우기로 저장한 곡 목록 (파일은 건드리지 않고 TuneKeeper 쪽에 기록).

곡마다 경로·크기·수정 시각·음원 지문(태그를 뺀 음원의 요약값)을 적어 둔다.
- 경로·크기·수정 시각이 같으면 바로 '저장한 곡'
- 다르면(이름 변경·이동·다른 프로그램에서 태그 수정) 음원 지문으로 다시 찾는다
곡당 수백 바이트라 곡이 많아도 작다.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from tunekeeper.storage.tagging import audio_fingerprint

REGISTRY_FILE = "filled.json"


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _stat(path: Path) -> tuple[int, int]:
    st = Path(path).stat()
    return st.st_size, int(st.st_mtime)


class FillRegistry:
    def __init__(self, file: Path):
        self.file = Path(file)
        self.entries: dict[str, dict] = {}          # 경로 key → {path, fp, size, mtime, saved_at}
        if self.file.exists():
            try:
                data = json.loads(self.file.read_text(encoding="utf-8"))
                self.entries = {_key(e["path"]): e for e in data.get("entries", []) if e.get("path")}
            except (ValueError, KeyError, OSError, TypeError):
                self.entries = {}

    @property
    def exists(self) -> bool:
        return self.file.exists()

    def add(self, path: Path, when: datetime | None = None) -> None:
        path = Path(path)
        fp = audio_fingerprint(path)
        for k in [k for k, e in self.entries.items()       # 옮겨서 다시 저장한 곡: 예전 경로 기록 정리
                  if e.get("fp") == fp and not Path(e["path"]).exists()]:
            del self.entries[k]
        size, mtime = _stat(path)
        self.entries[_key(path)] = {"path": str(path), "fp": fp, "size": size, "mtime": mtime,
                                    "saved_at": (when or datetime.now()).isoformat(timespec="seconds")}

    def remove(self, path: Path) -> None:
        self.entries.pop(_key(path), None)

    def find(self, paths: list[Path], folder: Path | None = None) -> dict[str, str]:
        """저장한 곡 찾기 → {경로 key: 저장 시각}. 기록도 지금 상태로 고쳐 둔다 (save 필요).

        경로·크기·시각이 같으면 바로 찾고, 아니면 지문으로 찾는다 (다른 프로그램이 태그를 고친 곡,
        이름을 바꾸거나 옮긴 곡). folder(지금 연 폴더) 안에서 사라진 곡의 기록은 정리한다.
        """
        found: dict[str, str] = {}
        changed: list[Path] = []                    # 경로는 같은데 크기·시각이 바뀐 곡
        others: list[Path] = []                     # 기록에 경로가 없는 곡
        for p in paths:
            e = self.entries.get(_key(p))
            if e is None:
                others.append(p)
                continue
            try:
                if _stat(p) == (e["size"], e["mtime"]):
                    found[_key(p)] = e["saved_at"]
                else:
                    changed.append(p)
            except OSError:
                continue
        missing = {k for k, e in self.entries.items() if not Path(e["path"]).exists()}
        by_fp: dict[str, list[str]] = {}
        for k, e in self.entries.items():
            by_fp.setdefault(e.get("fp", ""), []).append(k)
        # 지문 계산은 필요할 때만: 바뀐 곡, 그리고 어딘가에서 사라진 기록이 있을 때의 나머지 곡
        for p in changed + (others if missing else []):
            try:
                fp = audio_fingerprint(p)
            except OSError:
                continue
            k = _key(p)
            if k in self.entries:                   # 같은 자리 곡: 지문이 같으면 태그만 바뀐 것
                e = self.entries[k]
                if e.get("fp") == fp:
                    found[k] = e["saved_at"]
                    e["size"], e["mtime"] = _stat(p)
                else:
                    del self.entries[k]             # 다른 곡으로 바뀜
                continue
            moved = [m for m in by_fp.get(fp, []) if m in missing and m in self.entries]
            if moved:                               # 이름을 바꾸거나 옮긴 곡
                e = self.entries.pop(moved[0])
                missing.discard(moved[0])
                e["path"], (e["size"], e["mtime"]) = str(p), _stat(p)
                self.entries[k] = e
                found[k] = e["saved_at"]
        if folder is not None:                       # 연 폴더 안에서 지워진 곡
            root = _key(folder) + os.sep
            for k in [k for k in missing if k.startswith(root) and k in self.entries]:
                del self.entries[k]
        return found

    def save(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_name(self.file.name + ".tmp")
        tmp.write_text(json.dumps({"entries": list(self.entries.values())}, ensure_ascii=False, indent=0),
                       encoding="utf-8")
        os.replace(tmp, self.file)
