"""정보 채우기: 폴더의 MP3 를 읽고, 인터넷에서 곡 정보·아트·가사를 찾아, 사용자가 확인한 뒤 저장한다.

- 인터넷 요청은 find_all / manual_search / find_lyrics / artwork 를 부를 때만 보낸다 (검색어만 전송)
- 파일은 save 에서만 고치고, 고치기 전에 원래 태그를 되돌리기 기록에 남긴다
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from tunekeeper.domain.errors import MuError, OnlineError, RateLimitedError
from tunekeeper.domain.fill import (Candidate, FillStatus, LyricsHit, LyricsSource, MetadataSource,
                                    artist_alias, compose, guess_from_filename, judge, line_count,
                                    lyrics_link, norm, pick_lyrics, same_lyrics)
from tunekeeper.domain.tags import TagChange, TagMode, TagValues
from tunekeeper.storage import naming, tagging
from tunekeeper.storage.fill_registry import REGISTRY_FILE, FillRegistry
from tunekeeper.storage.undo_store import UndoEntry, UndoRecord, later_records, list_records, purge_old

log = logging.getLogger(__name__)

MAX_CANDIDATES = 5
RETRY_WAITS = (20.0, 60.0)        # 검색 서버가 거부하면 쉬었다가 다시 시도
RECORD_DIRNAME = ".tunekeeper"
LYRICS_SOURCE_NAME = "LRCLIB"


@dataclass
class FillItem:
    path: Path
    query_title: str                       # 내 값: 태그 또는 파일명에서 얻은 곡명
    query_artist: str
    from_filename: bool = False            # 내 값을 파일명에서 추정함
    untrusted_tags: bool = False           # 곡명 태그 없이 채널명·영상 제목만 든 태그 (유튜브 다운로더)
    file_tags: dict[str, str] = field(default_factory=dict)
    has_art: bool = False
    existing_lyrics: str = ""
    candidates: list[Candidate] = field(default_factory=list)
    chosen: int | None = None
    values: TagValues = field(default_factory=TagValues)
    status: FillStatus = FillStatus.PENDING
    reason: str = ""
    checked: bool = False
    lyrics: str = ""                       # 가사 DB에서 가져온 가사
    lyrics_source: str = ""
    lyrics_searched: bool = False          # 가사 DB를 한 번이라도 찾아봤는지 (못 찾았어도 True)
    lyrics_edited: bool = False
    edited_lyrics: str = ""                # 사용자가 직접 고치거나 붙여넣은 가사
    use_fetched: bool = False              # 기존 가사가 있을 때 가져온 가사로 바꿀지 (기본: 기존 유지)
    include_lyrics: bool = True            # 기존 가사가 없을 때 가사를 넣을지
    edited_fields: set[str] = field(default_factory=set)   # 직접 고친 칸 (백업 폴더에서도 덮어씀)
    art: bytes | None = None               # 받아 둔 앨범 아트 (미리보기·저장에 재사용)
    art_url: str = ""
    custom_art: bytes | None = None        # 사용자가 붙여넣은 이미지 (JPEG, 있으면 검색 아트보다 우선)
    custom_preview: bytes | None = None    # 붙여넣은 이미지의 화면용 PNG
    undo_ref: tuple[Path, int] | None = None   # 저장한 곡: (되돌리기 기록 폴더, 기록 안 번호)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def candidate(self) -> Candidate | None:
        if self.chosen is None or not (0 <= self.chosen < len(self.candidates)):
            return None
        return self.candidates[self.chosen]

    @property
    def lyrics_lines(self) -> int:
        return line_count(self.lyrics)

    def lyrics_to_write(self, want_lyrics: bool) -> tuple[str | None, bool]:
        """저장할 가사와 기존 가사를 덮어쓸지. (None, False)면 가사를 건드리지 않는다."""
        if not want_lyrics:
            return None, False
        if self.existing_lyrics:
            if self.lyrics_edited:
                return self.edited_lyrics, True
            if self.use_fetched and self.lyrics:
                return self.lyrics, True
            return None, False
        if not self.include_lyrics:
            return None, False
        text = self.edited_lyrics if self.lyrics_edited else self.lyrics
        return (text or None), False

    @property
    def lyrics_kind(self) -> str:
        """목록 표시용: 기존 / 교체 / 직접 / 새로 / ''."""
        if self.lyrics_edited:
            return "직접"
        if self.existing_lyrics:
            return "교체" if self.use_fetched and self.lyrics else "기존"
        return "새로" if self.include_lyrics and self.lyrics else ""


@dataclass
class FillTarget:
    folder: Path
    is_backup: bool                        # 백업 폴더: 빈 항목만 채우고 이름은 바꾸지 않음
    items: list[FillItem]

    @property
    def tag_mode(self) -> TagMode:
        return TagMode.FILL_EMPTY if self.is_backup else TagMode.UNIFY


@dataclass
class FillResult:
    saved: list[tuple[str, list[TagChange]]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    undo_folder: Path | None = None
    cancelled: bool = False


# ---------------------------------------------------------------- 폴더 읽기

def is_backup_folder(folder: Path, backup_dir: str | Path | None = None) -> bool:
    folder = Path(folder)
    if (folder / RECORD_DIRNAME).is_dir():
        return True
    if backup_dir:
        try:
            return folder.resolve() == Path(backup_dir).resolve() or Path(backup_dir).resolve() in folder.resolve().parents
        except OSError:
            return False
    return False


def read_item(path: Path) -> FillItem:
    path = Path(path)
    try:
        tags = tagging.read_tags(path)
        art = tagging.read_art(path) is not None
        lyrics = tagging.read_lyrics(path)
    except Exception as e:  # noqa: BLE001 - 깨진 태그는 없는 것으로 본다
        log.warning("태그 읽기 실패 %s: %s", path, e)
        tags, art, lyrics = {}, False, ""
    title, artist = tags.get("곡명", "").strip(), tags.get("아티스트", "").strip()
    from_name = untrusted = False
    if not title:
        # 곡명 태그가 없으면 다른 태그도 믿지 않는다: 유튜브 다운로더는 아티스트에 채널 이름,
        # 앨범에 영상 제목을 넣는다. 이때는 파일명이 더 정확하다.
        untrusted = any(v.strip() for v in tags.values())
        artist, title = guess_from_filename(path.stem)
        from_name = True
    return FillItem(path=path, query_title=title, query_artist=artist, from_filename=from_name,
                    untrusted_tags=untrusted, file_tags=tags, has_art=art, existing_lyrics=lyrics,
                    values=TagValues(title=title, artist=artist))


def scan_folder(folder: Path, backup_dir: str | Path | None = None, undo_root: Path | None = None) -> FillTarget:
    """폴더의 곡을 읽는다. undo_root 를 주면 TuneKeeper로 저장한 곡은 '저장됨'으로 표시한다."""
    folder = Path(folder)
    files = sorted((p for p in folder.rglob("*")
                    if p.is_file() and tagging.supports(p.suffix) and RECORD_DIRNAME not in p.parts),
                   key=lambda p: str(p).lower())
    items = [read_item(p) for p in files]
    if undo_root is not None:
        reg = open_registry(undo_root)
        found = reg.find(files, folder)
        reg.save()
        for it in items:
            when = found.get(_reg_key(it.path))
            if when:
                it.status, it.checked = FillStatus.SAVED, False
                it.reason = f"TuneKeeper로 저장한 곡입니다 ({when[5:7]}/{when[8:10]} {when[11:16]})."
    return FillTarget(folder, is_backup_folder(folder, backup_dir), items)


def _reg_key(path) -> str:
    import os
    return os.path.normcase(os.path.abspath(str(path)))


def open_registry(undo_root: Path) -> FillRegistry:
    """저장한 곡 목록. 처음 쓰면 남아 있는 되돌리기 기록에서 가져온다."""
    reg = FillRegistry(Path(undo_root).parent / REGISTRY_FILE)
    if not reg.exists:
        for rec in list_records(undo_root):
            for e in UndoRecord(rec).entries:
                p = Path(e.current)
                if not e.restored and p.is_file():
                    try:
                        reg.add(p)
                    except OSError:
                        pass
        reg.save()
    return reg


_FILE_FIELDS = {"title": "곡명", "artist": "아티스트", "album": "앨범", "album_artist": "앨범 아티스트",
                "genre": "장르", "year": "연도"}


def _pair(text: str) -> tuple[int | None, int | None]:
    parts = [p.strip() for p in (text or "").split("/")]
    nums = [int(p) if p.isdigit() else None for p in parts[:2]] + [None, None]
    return nums[0], nums[1]


def existing_fields(item: FillItem) -> set[str]:
    """파일에 이미 값이 있는 항목 (백업 폴더에서는 이 항목들을 바꾸지 않는다)."""
    have = {attr for attr, label in _FILE_FIELDS.items() if item.file_tags.get(label, "").strip()}
    if _pair(item.file_tags.get("트랙 번호", ""))[0]:
        have |= {"track_number", "track_count"}
    if _pair(item.file_tags.get("디스크 번호", ""))[0]:
        have |= {"disc_number", "disc_count"}
    return have


def file_values(item: FillItem) -> TagValues:
    """파일에 지금 들어 있는 값 (저장한 곡을 다시 고칠 때 칸을 채우는 용도)."""
    ft = item.file_tags
    year = ft.get("연도", "").strip()[:4]
    tn, tc = _pair(ft.get("트랙 번호", ""))
    dn, dc = _pair(ft.get("디스크 번호", ""))
    return TagValues(title=ft.get("곡명", "").strip() or item.query_title,
                     artist=ft.get("아티스트", "").strip() or item.query_artist,
                     album=ft.get("앨범", "").strip(), album_artist=ft.get("앨범 아티스트", "").strip(),
                     genre=ft.get("장르", "").strip(), year=int(year) if year.isdigit() else None,
                     track_number=tn, track_count=tc, disc_number=dn, disc_count=dc)


def effective_values(target: FillTarget, item: FillItem) -> TagValues:
    """저장했을 때 실제로 파일에 남을 값 (백업 폴더는 기존 값이 우선)."""
    v = item.values
    if not target.is_backup:
        return v
    have, ft, changes = existing_fields(item) - item.edited_fields, item.file_tags, {}
    for attr, label in _FILE_FIELDS.items():
        if attr in have:
            raw = ft[label].strip()
            changes[attr] = (int(raw[:4]) if raw[:4].isdigit() else v.year) if attr == "year" else raw
    if "track_number" in have:
        changes["track_number"], changes["track_count"] = _pair(ft["트랙 번호"])
    if "disc_number" in have:
        changes["disc_number"], changes["disc_count"] = _pair(ft["디스크 번호"])
    return replace(v, **changes)


# ---------------------------------------------------------------- 검색·저장

class FillService:
    def __init__(self, meta: MetadataSource, lyrics: LyricsSource | None,
                 retry_waits: tuple[float, ...] = RETRY_WAITS, sleep: Callable[[float], None] | None = None):
        self.meta, self.lyrics_src = meta, lyrics
        self.retry_waits = retry_waits
        self.cancel = threading.Event()
        self._previews: dict[tuple[str, int], bytes] = {}
        self._sleep = sleep or (lambda s: self.cancel.wait(s))

    # -- 인터넷 호출 (거부되면 쉬었다 재시도)
    def _call(self, fn, *args):
        for wait in (*self.retry_waits, None):
            try:
                return fn(*args)
            except RateLimitedError:
                if wait is None or self.cancel.is_set():
                    raise
                log.info("검색 거부됨, %.0f초 후 재시도", wait)
                self._sleep(wait)

    def _search(self, term: str) -> list[Candidate]:
        return self._call(self.meta.search, term) if term.strip() else []

    # -- 곡 하나
    def lookup(self, item: FillItem, keep_mine: bool = True, want_lyrics: bool = True) -> None:
        """곡 하나를 검색해 후보·상태·적용할 값을 정한다. 인터넷 오류는 item 상태로 남긴다."""
        try:
            term = f"{item.query_artist} {item.query_title}".strip()
            cands = self._search(term)
            if not cands and item.query_artist and item.query_title:
                cands = self._search(item.query_title)
            self._set_candidates(item, cands, keep_mine)
            if item.status is FillStatus.REVIEW and item.candidate is not None:
                self._verify_by_lyrics(item, keep_mine, want_lyrics)
            if want_lyrics and item.candidate is not None and not item.lyrics:
                self.find_lyrics(item)
        except MuError as e:
            item.status, item.reason, item.checked = FillStatus.ERROR, str(e), False
            log.warning("검색 실패 %s: %s", item.name, e)

    def _lyrics_hits(self, title: str, artist: str) -> list[LyricsHit]:
        if self.lyrics_src is None or not title:
            return []
        try:
            return self._call(self.lyrics_src.search, title, artist)
        except OnlineError as e:
            log.info("가사 DB 확인 실패 %s / %s: %s", title, artist, e)
            return []

    def _verify_by_lyrics(self, item: FillItem, keep_mine: bool, want_lyrics: bool) -> None:
        """표기가 달라 '확인 필요'가 된 곡을 가사 DB로 다시 확인한다.

        가사 DB 결과 제목에 두 곡명이 함께 있거나("Through the Night (밤편지)"),
        아티스트가 같고 가사 첫 부분이 같으면 같은 곡으로 보고 자동 선택한다.
        파일명이 '곡명 - 아티스트' 순서였을 수도 있어 뒤집어서도 확인한다.
        """
        c = item.candidate
        pairs = [(item.query_title, item.query_artist, False)]
        if item.query_artist:
            pairs.append((item.query_artist, item.query_title, True))
        cand_hits: list[LyricsHit] | None = None
        for title, artist, swapped in pairs:
            mine = self._lyrics_hits(title, artist)
            if not mine and artist and not artist_alias(artist, c.artist, []):
                mine = self._lyrics_hits(title, c.artist)
            ok = lyrics_link(title, c, mine)
            if not ok and mine and artist_alias(artist, c.artist, mine):
                if cand_hits is None:
                    cand_hits = self._lyrics_hits(c.title, c.artist)
                ok = same_lyrics(mine, cand_hits)
            if ok:
                if swapped:
                    item.query_title, item.query_artist = title, artist
                item.status, item.checked = FillStatus.AUTO, True
                if norm(title) == norm(c.title):     # 곡명은 같고 가수 표기만 다름 (박효신 = Park Hyo Shin)
                    item.reason = f"가사 DB로 같은 가수임을 확인했습니다 ({artist} = {c.artist})."
                else:
                    item.reason = f"가사 DB로 같은 곡임을 확인했습니다 ({title} = {c.title})."
                self.recompose(item, keep_mine)
                if want_lyrics:
                    hit = pick_lyrics(mine + (cand_hits or []), [artist, c.artist])
                    if hit:
                        item.lyrics, item.lyrics_source = hit.text, LYRICS_SOURCE_NAME
                        item.lyrics_searched = True
                return

    def manual_search(self, item: FillItem, term: str, keep_mine: bool = True, want_lyrics: bool = True) -> None:
        """사용자가 직접 입력한 검색어로 다시 찾는다. 결과는 확인 필요 상태로 둔다."""
        cands = self._search(term)
        self._set_candidates(item, cands, keep_mine)
        if item.status is FillStatus.AUTO:
            item.status, item.checked = FillStatus.REVIEW, False
            item.reason = "직접 검색한 결과입니다. 확인 후 확정해 주세요."
        if want_lyrics and item.candidate is not None:
            self.find_lyrics(item)

    def _set_candidates(self, item: FillItem, cands: list[Candidate], keep_mine: bool) -> None:
        j = judge(item.query_title, item.query_artist, cands)
        if j.index is not None:
            rest = [c for i, c in enumerate(cands) if i != j.index]
            cands = [cands[j.index]] + rest
        item.candidates = cands[:MAX_CANDIDATES]
        item.chosen = 0 if item.candidates else None
        c = item.candidate
        if j.swapped:
            item.query_title, item.query_artist = item.query_artist, item.query_title
        elif j.from_combined and c is not None:
            item.query_title, item.query_artist = c.title, c.artist
        item.status, item.reason = j.status, j.reason
        item.checked = j.status is FillStatus.AUTO
        item.art, item.art_url = None, c.artwork_url if c else ""
        self.recompose(item, keep_mine)

    def choose(self, item: FillItem, index: int, keep_mine: bool = True, want_lyrics: bool = True) -> None:
        """후보를 바꾼다. 가사는 사용자가 고치지 않았으면 새 후보 기준으로 다시 찾는다."""
        item.chosen = index
        c = item.candidate
        item.art, item.art_url = None, c.artwork_url if c else ""
        self.recompose(item, keep_mine)
        if want_lyrics:
            self.find_lyrics(item)

    @staticmethod
    def recompose(item: FillItem, keep_mine: bool) -> None:
        item.values = compose(item.query_title, item.query_artist, item.candidate, keep_mine)
        item.edited_fields = set()          # 후보가 바뀌면 직접 고친 값도 새로 정한다

    @staticmethod
    def confirm(item: FillItem, values: TagValues | None = None, edited: set[str] | None = None) -> None:
        """확정. edited 는 직접 고친 칸 (백업 폴더에서도 기존 값을 덮어쓴다)."""
        if values is not None:
            item.values = values
        if edited is not None:
            item.edited_fields = set(edited)
        item.status, item.checked = FillStatus.CONFIRMED, True

    @staticmethod
    def set_lyrics(item: FillItem, text: str) -> None:
        """사용자가 가사를 직접 고침/붙여넣음 → 저장 때 그 내용으로 넣는다 (기존 가사도 덮어씀)."""
        item.edited_lyrics, item.lyrics_edited = text.strip(), True

    @staticmethod
    def clear_edited_lyrics(item: FillItem) -> None:
        item.edited_lyrics, item.lyrics_edited = "", False

    @staticmethod
    def set_custom_art(item: FillItem, jpeg: bytes | None, preview: bytes | None = None) -> None:
        item.custom_art, item.custom_preview = jpeg, preview

    def ensure_lyrics(self, item: FillItem) -> FillItem:
        """가사 DB를 아직 찾아보지 않았으면 이 곡만 찾는다 (팝업을 열 때)."""
        if not item.lyrics_searched and not item.lyrics:
            self.find_lyrics(item)
        return item

    def find_lyrics(self, item: FillItem) -> None:
        if self.lyrics_src is None:
            return
        c = item.candidate
        titles = [item.query_title] + ([c.title] if c else [])
        artists = [item.query_artist] + ([c.artist] if c else [])
        tried, hit = set(), None
        for t, a in [(titles[0], artists[0]), (titles[0], artists[-1]), (titles[-1], artists[-1])]:
            if not t or (t, a) in tried:
                continue
            tried.add((t, a))
            try:
                hit = pick_lyrics(self._call(self.lyrics_src.search, t, a), artists)
            except OnlineError as e:
                log.warning("가사 검색 실패 %s: %s", item.name, e)
                return                          # 다음에 다시 찾을 수 있게 searched 는 그대로
            if hit:
                break
        item.lyrics_searched = True
        item.lyrics = hit.text if hit else ""
        item.lyrics_source = LYRICS_SOURCE_NAME if hit else ""

    def artwork(self, item: FillItem) -> bytes | None:
        """앨범 아트를 받아 둔다 (한 번만). 실패하면 None."""
        if item.art is None and item.art_url:
            try:
                item.art = self._call(self.meta.artwork, item.art_url)
            except OnlineError as e:
                log.warning("앨범 아트 받기 실패 %s: %s", item.name, e)
        return item.art

    def preview_art(self, url: str, size: int) -> bytes | None:
        """화면 미리보기용 작은 PNG (같은 주소는 한 번만 받음). 실패하면 None."""
        if not url:
            return None
        key = (url, size)
        if key not in self._previews:
            try:
                self._previews[key] = self.meta.preview(url, size)
            except OnlineError as e:
                log.info("미리보기 아트 실패: %s", e)
                return None
        return self._previews[key]

    # -- 여러 곡
    def find_all(self, items: list[FillItem], keep_mine: bool = True, want_lyrics: bool = True,
                 on_progress: Callable[[int, int, FillItem], None] | None = None,
                 include_saved: bool = False) -> bool:
        """곡들을 찾는다 (저장한 곡은 include_saved 일 때만). 취소되면 False."""
        todo = [i for i in items if include_saved or i.status is not FillStatus.SAVED]
        for n, item in enumerate(todo, 1):
            if self.cancel.is_set():
                return False
            if on_progress:
                on_progress(n, len(todo), item)
            self.lookup(item, keep_mine, want_lyrics)
        return not self.cancel.is_set()

    def save(self, target: FillTarget, items: list[FillItem], undo_root: Path, rename: bool = True,
             want_lyrics: bool = True,
             on_progress: Callable[[int, int, FillItem], None] | None = None) -> FillResult:
        result = FillResult()
        todo = [i for i in items if i.checked]
        if not todo:
            return result
        undo = UndoRecord.create(undo_root)
        result.undo_folder = undo.folder
        rename = rename and not target.is_backup
        for n, item in enumerate(todo, 1):
            if self.cancel.is_set():
                result.cancelled = True
                break
            if on_progress:
                on_progress(n, len(todo), item)
            self._save_one(item, target.tag_mode, rename, want_lyrics, undo, result)
        saved = [i for i in todo if i.status is FillStatus.SAVED]
        if saved:
            try:
                reg = open_registry(undo_root)
                for it in saved:
                    reg.add(it.path)
                reg.save()
            except OSError as e:          # 기록 실패는 저장 자체를 막지 않는다 (다음에 다시 찾을 뿐)
                log.warning("저장한 곡 목록 기록 실패: %s", e)
        log.info("정보 저장: 저장 %d, 실패 %d, 되돌리기 %s", len(result.saved), len(result.failed), undo.folder)
        return result

    def _save_one(self, item: FillItem, mode: TagMode, rename: bool, want_lyrics: bool,
                  undo: UndoRecord, result: FillResult) -> None:
        art = item.custom_art or self.artwork(item)
        lyrics, replace_lyrics = item.lyrics_to_write(want_lyrics)
        force = item.edited_fields if mode is TagMode.FILL_EMPTY else set()
        path = item.path
        try:
            entry = undo.snapshot(path)
        except Exception as e:  # noqa: BLE001
            result.failed.append((item.name, f"원래 태그를 보관하지 못해 건너뜀: {e}"))
            return
        try:
            changes = tagging.apply_tags(path, item.values, mode, art=art, lyrics=lyrics,
                                         replace_lyrics=replace_lyrics, force=force,
                                         clear_empty=item.untrusted_tags and mode is TagMode.UNIFY)
        except Exception as e:  # noqa: BLE001 - 파일이 열려 있는 등. 원본은 그대로
            undo.discard(entry)
            result.failed.append((item.name, str(e)))
            log.warning("정보 저장 실패 %s: %s", path, e)
            return
        undo.commit(entry, path)
        item.undo_ref = (undo.folder, len(undo.entries) - 1)
        if rename:
            stem = naming.flat_stem(item.values.artist, item.values.title, path.stem)
            try:
                new_path = naming.rename_in_folder(path, stem)
            except OSError as e:
                result.failed.append((item.name, f"정보는 저장했지만 이름을 바꾸지 못했습니다: {e}"))
                new_path = path
            if new_path != path:
                changes.append(TagChange("파일 이름", path.name, new_path.name))
                undo.commit_rename(entry, new_path)
                item.path = new_path
        if not art and item.art_url:
            changes.append(TagChange("앨범 아트", "", "받기 실패 (나중에 다시 시도)"))
        log.info("정보 저장 %s: %s", item.path, "; ".join(map(str, changes)) or "변경 없음")
        result.saved.append((item.path.name, changes))
        item.status, item.checked = FillStatus.SAVED, False
        item.has_art = item.has_art or bool(art)
        if lyrics:
            item.existing_lyrics = lyrics
            item.use_fetched = False
            self.clear_edited_lyrics(item)


UNDO_KEEP_DAYS = 3


def purge_undo(undo_root: Path, days: float = UNDO_KEEP_DAYS) -> int:
    """오래된 되돌리기 기록 정리 (기본 3일). 저장한 곡 목록은 그대로 둔다."""
    open_registry(undo_root)       # 처음이면 지우기 전에 되돌리기 기록에서 저장한 곡 목록을 가져 둔다
    n = purge_old(undo_root, days)
    if n:
        log.info("되돌리기 기록 %d개 정리 (%g일 지남)", n, days)
    return n


def undo_records(undo_root: Path) -> list[Path]:
    return list_records(undo_root)


@dataclass
class UndoOutcome:
    done: int = 0
    errors: list[str] = field(default_factory=list)
    restored: list[tuple[str, str]] = field(default_factory=list)   # (되돌리기 전 경로, 되돌린 경로)


def record_entries(folder: Path) -> list[UndoEntry]:
    return UndoRecord(folder).entries


def record_remaining(folder: Path) -> tuple[int, int]:
    """(아직 안 되돌린 곡 수, 전체 곡 수)."""
    rec = UndoRecord(folder)
    return rec.remaining, len(rec.entries)


def later_saves(undo_root: Path, folder: Path, indexes: list[int]) -> dict[str, list[Path]]:
    """고른 곡 중 이 기록 뒤에 다시 저장한 곡 → 그 뒤 기록들."""
    entries = UndoRecord(folder).entries
    out = {}
    for i in indexes:
        if 0 <= i < len(entries) and not entries[i].restored:
            later = later_records(undo_root, folder, entries[i])
            if later:
                out[Path(entries[i].current).name] = later
    return out


def undo_selected(folder: Path, indexes: list[int] | None = None) -> UndoOutcome:
    """기록에서 고른 곡(없으면 남은 곡 전부)을 되돌린다."""
    rec = UndoRecord(folder)
    before = [(e.restored, e.current) for e in rec.entries]
    done, errors = rec.restore(indexes)
    restored = [(before[i][1], e.original) for i, e in enumerate(rec.entries) if e.restored and not before[i][0]]
    if restored:                                   # 되돌린 곡은 '저장한 곡' 목록에서도 뺀다
        try:
            reg = open_registry(Path(folder).parent)
            for cur, orig in restored:
                reg.remove(Path(cur))
                reg.remove(Path(orig))
            reg.save()
        except OSError as e:
            log.warning("저장한 곡 목록 정리 실패: %s", e)
    log.info("되돌리기 %s %s: 복구 %d, 실패 %d", folder, "전체" if indexes is None else indexes, done, len(errors))
    return UndoOutcome(done, errors, restored)


def undo(folder: Path) -> tuple[int, list[str]]:
    out = undo_selected(folder)
    return out.done, out.errors


def undo_items(items: list[FillItem]) -> UndoOutcome:
    """저장한 곡들을 저장 전으로 되돌린다 (곡마다 기록한 저장 회차에서)."""
    by_record: dict[Path, list[int]] = {}
    for it in items:
        if it.undo_ref is not None:
            by_record.setdefault(it.undo_ref[0], []).append(it.undo_ref[1])
    total = UndoOutcome()
    for folder, idxs in by_record.items():
        out = undo_selected(folder, idxs)
        total.done += out.done
        total.errors += out.errors
        total.restored += out.restored
    return total


def clipboard_art(preview_size: int) -> tuple[bytes, bytes]:
    """클립보드 이미지 → (저장용 JPEG, 화면용 PNG). 못 쓰면 ArtImageError."""
    from tunekeeper.desktop.clipboard_image import read_clipboard_art
    return read_clipboard_art(preview_size)


def make_service() -> FillService:
    """실제 인터넷 소스를 쓰는 서비스 (조립)."""
    from tunekeeper.online.itunes import ItunesSource
    from tunekeeper.online.lrclib import LrclibSource
    return FillService(ItunesSource(), LrclibSource())
