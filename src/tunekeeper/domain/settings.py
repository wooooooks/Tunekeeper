"""사용자 설정."""
from __future__ import annotations

from dataclasses import dataclass

from tunekeeper.domain.tags import TagMode


@dataclass(frozen=True)
class AppSettings:
    backup_dir: str = ""
    record_dir: str = ""          # 빈 값이면 백업 폴더/.tunekeeper
    tag_mode: TagMode = TagMode.UNIFY
    # 정보 채우기
    fill_dir: str = ""
    fill_rename: bool = True       # 새 음원 폴더에서 '아티스트 - 곡명' 으로 이름 바꾸기
    fill_lyrics: bool = True       # 가사 넣기
    fill_keep_mine: bool = True    # 곡명·아티스트는 내 값 유지
    fill_auto_find: bool = True    # 새 음원 폴더를 열면 바로 정보 찾기
