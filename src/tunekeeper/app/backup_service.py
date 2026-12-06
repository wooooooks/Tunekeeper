"""유스케이스: 선택한 곡을 백업 폴더로 증분 백업한다.

곡마다 판단:
  - 백업 불가(Apple Music/파일 없음)          → 기록만
  - 이력 있음 + 같은 크기 + 파일 존재
        태그 요약값 같음                       → 건너뜀
        태그 요약값 다름                       → 태그 갱신 + 경로 이동 (다시 받지 않음)
  - 그 밖                                     → 새로 받음 (.part → 크기 확인 → 태그 → 최종 이름)
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePath
from typing import BinaryIO, Callable, Protocol

from tunekeeper.domain.backup import BackupProgress, BackupResult, Outcome, PlanStatus, TrackResult
from tunekeeper.domain.errors import (BackupCancelled, DeviceDisconnectedError,
                                     InsufficientSpaceError, MuError)
from tunekeeper.domain.models import Availability, DeviceInfo, Track
from tunekeeper.domain.tags import TagMode, TagValues
from tunekeeper.storage import naming, tagging
from tunekeeper.storage.report_writer import write_play_info, write_report
from tunekeeper.storage.state_store import STATE_DB, BackupRecord, StateStore

DEFAULT_RECORD_DIRNAME = ".tunekeeper"
SPACE_MARGIN = 50 * 1024**2   # 태그 기록 등으로 늘어나는 용량 여유분

log = logging.getLogger(__name__)


class FileSource(Protocol):
    def copy_to(self, path: str, out: BinaryIO, limit: int | None = None,
                on_progress: Callable[[int], None] | None = None) -> int: ...


@dataclass(frozen=True)
class BackupOptions:
    backup_dir: Path
    record_dir: Path | None = None          # None 이면 백업 폴더/.tunekeeper
    tag_mode: TagMode = TagMode.UNIFY

    @property
    def resolved_record_dir(self) -> Path:
        return Path(self.record_dir) if self.record_dir else Path(self.backup_dir) / DEFAULT_RECORD_DIRNAME


ProgressCallback = Callable[[BackupProgress], None]


class BackupService:
    def __init__(self, source: FileSource, device: DeviceInfo, options: BackupOptions,
                 on_progress: ProgressCallback | None = None, cancel: threading.Event | None = None,
                 device_pids: set[int] | None = None):
        """device_pids: 아이폰에 있는 모든 곡 번호 (일부만 골라 백업할 때도 전체). 없으면 tracks 기준."""
        self._device_pids = device_pids
        self._relinked: set[int] = set()
        self._src = source
        self._device = device
        self._opt = options
        self._on_progress = on_progress
        self._cancel = cancel or threading.Event()
        self._root = Path(options.backup_dir)
        self._bytes_done = 0
        self._bytes_total = 0

    # ------------------------------------------------------------ 진입점
    def run(self, tracks: list[Track]) -> BackupResult:
        record_dir = self._opt.resolved_record_dir
        self._root.mkdir(parents=True, exist_ok=True)
        state = StateStore(record_dir)
        result = BackupResult(device=self._device, backup_dir=str(self._root), record_dir=str(record_dir),
                              tag_mode=self._opt.tag_mode, started_at=datetime.now())
        try:
            pids = self._device_pids if self._device_pids is not None else {t.pid for t in tracks}
            for new_pid, old in find_relinks(state, self._root, tracks, pids).items():
                size = next(t.file_size for t in tracks if t.pid == new_pid)
                state.relink(old.pid, new_pid, size)
                self._relinked.add(new_pid)
            result.relinked = len(self._relinked)
            if self._relinked:
                log.info("아이폰에 다시 넣은 곡 %d개를 기존 백업과 연결", len(self._relinked))
            to_download = [t for t in tracks if t.is_backupable and not self._is_current(state, t)]
            self._bytes_total = sum(t.file_size for t in to_download)
            self._check_space(self._bytes_total)

            for index, track in enumerate(tracks, 1):
                if self._cancel.is_set():
                    raise BackupCancelled()
                self._report(index, len(tracks), track)
                try:
                    r = self._process(state, track, index, len(tracks))
                    if track.pid in self._relinked:
                        r.message = (RELINK_NOTE + (" · " + r.message if r.message else ""))
                    result.results.append(r)
                except (BackupCancelled, DeviceDisconnectedError):
                    raise
                except (MuError, OSError) as e:
                    log.warning("백업 실패: %s (%s): %s", track.title, track.device_path, e)
                    result.results.append(TrackResult(track, Outcome.FAILED, message=str(e)))
        except (BackupCancelled, DeviceDisconnectedError) as e:
            result.stopped_reason = str(e)
            done = {r.track.pid for r in result.results}
            result.results += [TrackResult(t, Outcome.NOT_RUN) for t in tracks if t.pid not in done]
        finally:
            state.close()
        result.finished_at = datetime.now()
        log.info("백업 종료: %s%s", {o.name: result.count(o) for o in Outcome if result.count(o)},
                 f" / 멈춤: {result.stopped_reason}" if result.stopped_reason else "")
        result.report_path = str(write_report(result, record_dir))
        result.play_info_path = str(write_play_info(result, record_dir))
        return result

    # ------------------------------------------------------------ 곡 하나 처리
    def _process(self, state: StateStore, track: Track, index: int, total: int) -> TrackResult:
        if track.availability is Availability.APPLE_MUSIC:
            return TrackResult(track, Outcome.APPLE_MUSIC)
        if track.availability is not Availability.AVAILABLE:
            return TrackResult(track, Outcome.NO_FILE)

        values = TagValues.from_track(track)
        fingerprint = values.fingerprint(self._opt.tag_mode)
        record = state.get(track.pid)

        if self._is_current(state, track):
            if record.fingerprint == fingerprint:
                return TrackResult(track, Outcome.SKIPPED, rel_path=record.rel_path)
            return self._update_existing(state, track, record.rel_path, values, fingerprint)
        return self._download(state, track, values, fingerprint, index, total,
                              old_rel=record.rel_path if record else None)

    def _is_current(self, state: StateStore, track: Track) -> bool:
        return _is_current(state, self._root, track)

    def _update_existing(self, state, track, old_rel, values, fingerprint) -> TrackResult:
        old_path = self._root / old_rel
        changes, note = self._apply_tags(old_path, values, old_path.suffix)
        new_rel = self._target_rel(state, track, values)
        moved_from = ""
        if PurePath(new_rel) != PurePath(old_rel):
            new_path = self._root / new_rel
            new_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(old_path, new_path)
            self._remove_empty_dirs(old_path.parent)
            moved_from = old_rel
        state.save(track.pid, track.file_size, new_rel, fingerprint)
        return TrackResult(track, Outcome.UPDATED, rel_path=new_rel, tag_changes=changes,
                           moved_from=moved_from, message=note)

    def _download(self, state, track, values, fingerprint, index, total, old_rel) -> TrackResult:
        rel = self._target_rel(state, track, values)
        final = self._root / rel
        final.parent.mkdir(parents=True, exist_ok=True)
        part = final.with_name(final.name + ".part")
        try:
            with open(part, "wb") as f:
                written = self._src.copy_to(track.device_path, f,
                                            on_progress=lambda n: self._advance(n, index, total, track))
            if track.file_size and written != track.file_size:
                raise MuError(f"받은 크기가 다릅니다 (기기 {track.file_size} / 받음 {written} 바이트)")
            changes, note = self._apply_tags(part, values, final.suffix)
            os.replace(part, final)
        finally:
            if part.exists():
                part.unlink()
        if old_rel and PurePath(old_rel) != PurePath(rel) and (self._root / old_rel).is_file():
            (self._root / old_rel).unlink()       # 기기에서 음원이 바뀐 곡: 예전 백업본 정리
            self._remove_empty_dirs((self._root / old_rel).parent)
        state.save(track.pid, track.file_size, rel, fingerprint)
        return TrackResult(track, Outcome.COPIED, rel_path=rel, tag_changes=changes, message=note)

    # ------------------------------------------------------------ 보조
    def _apply_tags(self, path: Path, values: TagValues, suffix: str) -> tuple[list, str]:
        """(태그 변경 목록, 안내 메시지)"""
        if not tagging.supports(suffix):
            return [], f"{suffix} 형식은 태그 기록 미지원 (원본 그대로 저장)"
        return tagging.apply_tags(path, values, self._opt.tag_mode, suffix=suffix), ""

    def _target_rel(self, state: StateStore, track: Track, values: TagValues) -> str:
        suffix = PurePath(track.device_path).suffix
        base = naming.relative_path(values, suffix, PurePath(track.device_path).stem)
        for n in range(1, 1000):
            candidate = PurePath(naming.numbered(Path(base), n)).as_posix()
            owner = state.owner_of(candidate)
            if owner == track.pid or (owner is None and not (self._root / candidate).exists()):
                return candidate
        raise MuError(f"같은 이름의 파일이 너무 많습니다: {base}")

    def _check_space(self, needed: int) -> None:
        if not needed:
            return
        free = shutil.disk_usage(self._root).free
        if free < needed + SPACE_MARGIN:
            raise InsufficientSpaceError(needed + SPACE_MARGIN, free)

    def _advance(self, n: int, index: int, total: int, track: Track) -> None:
        if self._cancel.is_set():
            raise BackupCancelled()
        self._bytes_done += n
        self._report(index, total, track)

    def _report(self, index: int, total: int, track: Track) -> None:
        if self._on_progress:
            self._on_progress(BackupProgress(index, total, track, self._bytes_done, self._bytes_total))

    def _remove_empty_dirs(self, folder: Path) -> None:
        while folder != self._root and self._root in folder.parents:
            try:
                folder.rmdir()      # 비어 있을 때만 지워진다
            except OSError:
                return
            folder = folder.parent



def _is_current(state: StateStore, root: Path, track: Track) -> bool:
    """이력이 있고, 기기 원본 크기가 같고, 백업 파일이 남아 있으면 '이미 받은 곡'."""
    record = state.get(track.pid)
    return bool(record and record.device_size == track.file_size and (root / record.rel_path).is_file())


RELINK_SECONDS = 2.0
RELINK_NOTE = "아이폰에 다시 넣은 곡 → 기존 백업과 연결"


def find_relinks(state: StateStore, root: Path, tracks: list[Track], device_pids: set[int]) -> dict[int, BackupRecord]:
    """아이폰에서 지웠다 다시 넣어 번호가 바뀐 곡을 기존 백업 기록과 짝짓는다. {새 번호: 예전 기록}

    예전 기록: 번호가 이제 아이폰에 없고 백업 파일은 남아 있는 것.
    곡명·아티스트(표기 차이 무시)와 재생 시간(±2초)이 모두 같고, 짝이 하나로 정해질 때만 연결한다.
    애매하면 연결하지 않는다 (잘못 연결하는 것보다 새로 받는 편이 안전).
    """
    from tunekeeper.domain.fill import norm
    orphans: dict[tuple[str, str], list[tuple[BackupRecord, float]]] = {}
    for rec in state.all():
        path = root / rec.rel_path
        if rec.pid in device_pids or not path.is_file():
            continue
        try:
            tags = tagging.read_tags(path)
        except Exception:  # noqa: BLE001 - 읽지 못하는 파일은 짝짓지 않는다
            continue
        length = tagging.audio_length(path)
        if length is None:
            continue
        orphans.setdefault((norm(tags.get("곡명", "")), norm(tags.get("아티스트", ""))), []).append((rec, length))
    if not orphans:
        return {}
    matches: dict[int, BackupRecord] = {}
    claimed: dict[int, list[int]] = {}
    for t in tracks:
        if not t.is_backupable or not t.duration_ms or state.get(t.pid) is not None:
            continue
        key = (norm(t.title), norm(t.artist))
        if not key[0]:
            continue
        cands = [r for r, length in orphans.get(key, []) if abs(length - t.duration_ms / 1000) <= RELINK_SECONDS]
        if len(cands) == 1:
            matches[t.pid] = cands[0]
            claimed.setdefault(cands[0].pid, []).append(t.pid)
    for _old, new_pids in claimed.items():        # 예전 기록 하나에 새 곡 여럿이 걸리면 모두 취소
        if len(new_pids) > 1:
            for p in new_pids:
                matches.pop(p, None)
    return matches


def plan_statuses(tracks: list[Track], options: BackupOptions | None) -> dict[int, PlanStatus]:
    """백업하기 전에 곡마다 상태를 계산한다. 기록 폴더를 만들거나 바꾸지 않는다.

    options 가 None 이면(백업 폴더를 아직 고르지 않음) 백업 가능한 곡은 모두 '새 곡'.
    """
    statuses: dict[int, PlanStatus] = {}
    db = options.resolved_record_dir / STATE_DB if options else None
    state = StateStore(options.resolved_record_dir) if db and db.is_file() else None
    try:
        root = Path(options.backup_dir) if options else None
        relinks = find_relinks(state, root, tracks, {t.pid for t in tracks}) if state else {}
        for t in tracks:
            if t.availability is Availability.APPLE_MUSIC:
                statuses[t.pid] = PlanStatus.APPLE_MUSIC
            elif not t.is_backupable:
                statuses[t.pid] = PlanStatus.NO_FILE
            elif t.pid in relinks:                     # 다시 넣은 곡: 받지 않고 정보만 비교
                same = relinks[t.pid].fingerprint == TagValues.from_track(t).fingerprint(options.tag_mode)
                statuses[t.pid] = PlanStatus.BACKED_UP if same else PlanStatus.CHANGED
            elif state is None or not _is_current(state, root, t):
                statuses[t.pid] = PlanStatus.NEW
            elif state.get(t.pid).fingerprint == TagValues.from_track(t).fingerprint(options.tag_mode):
                statuses[t.pid] = PlanStatus.BACKED_UP
            else:
                statuses[t.pid] = PlanStatus.CHANGED
    finally:
        if state:
            state.close()
    return statuses


def default_selection(statuses: dict[int, PlanStatus]) -> set[int]:
    """처음 체크해 둘 곡: 새 곡 + 정보 변경."""
    return {pid for pid, s in statuses.items() if s in (PlanStatus.NEW, PlanStatus.CHANGED)}


def free_space(path: Path) -> int:
    """아직 없는 폴더면 존재하는 상위 폴더 기준으로 여유 공간을 구한다."""
    p = Path(path).resolve()
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def backup_from_device(options: BackupOptions, pids: set[int] | None = None, udid: str | None = None,
                       on_progress: ProgressCallback | None = None, cancel: threading.Event | None = None,
                       connector=None) -> BackupResult:
    """기기에 연결해 곡 목록을 읽고 백업한다. pids 를 주면 그 곡들만 백업한다."""
    from tunekeeper.app.library_service import read_library
    from tunekeeper.device.session import DeviceSession
    from tunekeeper.device.transport import tcp_usbmux_connector

    with DeviceSession(udid, connector or tcp_usbmux_connector) as session:
        tracks = read_library(session)
        all_pids = {t.pid for t in tracks}
        if pids is not None:
            tracks = [t for t in tracks if t.pid in pids]
        return BackupService(session.afc, session.info, options, on_progress, cancel,
                             device_pids=all_pids).run(tracks)
