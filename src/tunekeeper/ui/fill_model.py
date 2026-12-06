"""정보 채우기 목록의 표시 규칙 (위젯 없이 테스트할 수 있는 부분)."""
from __future__ import annotations

from tunekeeper.app.fill_service import FillItem, FillTarget, effective_values
from tunekeeper.domain.fill import FillStatus

FILL_FILTERS = [("전체", None), ("확인 필요", {FillStatus.REVIEW}),
                ("찾지 못함", {FillStatus.NOT_FOUND, FillStatus.ERROR}), ("저장됨", {FillStatus.SAVED})]
CHECKABLE = {FillStatus.AUTO, FillStatus.REVIEW, FillStatus.CONFIRMED}
WARN = {FillStatus.REVIEW, FillStatus.NOT_FOUND, FillStatus.ERROR}


def filter_labels(items: list[FillItem]) -> list[str]:
    out = []
    for name, group in FILL_FILTERS:
        n = len(items) if group is None else sum(i.status in group for i in items)
        out.append(f"{name} {n}")
    return out


def visible(items: list[FillItem], query: str, group: set | None) -> list[int]:
    """보이는 곡의 번호(목록 안 위치)."""
    q = query.strip().casefold()
    out = []
    for idx, it in enumerate(items):
        if group is not None and it.status not in group:
            continue
        if q:
            v = it.values
            hay = " ".join([it.name, v.title, v.artist, v.album]).casefold()
            if q not in hay:
                continue
        out.append(idx)
    return out


def lyrics_mark(item: FillItem, want_lyrics: bool) -> str:
    """기존(유지) / 교체(가져온 가사로) / 직접(고친 가사로) / ✓(새로 넣음)."""
    kind = item.lyrics_kind
    if not want_lyrics:
        return "기존" if item.existing_lyrics else ""
    if kind == "직접" and not item.existing_lyrics and not item.include_lyrics:
        return ""
    return "✓" if kind == "새로" else kind


def display_lyrics(text: str) -> str:
    """화면 표시용: 옛 맥(CR)·윈도우(CRLF) 줄바꿈도 줄이 나뉘어 보이게."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def row_values(target: FillTarget, item: FillItem, want_lyrics: bool) -> tuple:
    v = effective_values(target, item)
    return (item.name, v.title, v.artist, v.album, v.year or "", lyrics_mark(item, want_lyrics), item.status.value)


def check_kind(item: FillItem) -> str:
    if item.status not in CHECKABLE:
        return "na"
    return "on" if item.checked else "off"


def summary(items: list[FillItem]) -> str:
    if not items:
        return ""
    n_save = sum(i.checked and i.status in CHECKABLE for i in items)
    n_review = sum(i.status is FillStatus.REVIEW for i in items)
    n_pending = sum(i.status is FillStatus.PENDING for i in items)
    n_saved = sum(i.status is FillStatus.SAVED for i in items)
    parts = [f"{len(items)}곡"]
    if n_saved == len(items):
        parts.append("모두 저장한 곡입니다")
    elif n_pending + n_saved == len(items) and n_pending:
        parts.append(f"새 곡 {n_pending}곡 · [정보 찾기]를 눌러 시작하세요" if n_saved
                     else "[정보 찾기]를 눌러 시작하세요")
    else:
        parts.append(f"저장할 곡 {n_save}곡")
        if n_review:
            parts.append(f"확인 필요 {n_review}곡")
    return " · ".join(parts)


def review_order(items: list[FillItem], shown: list[int]) -> list[int]:
    """[확인 필요 곡 검토] 순서: 화면에 보이는 순서대로 확인 필요 곡만."""
    return [i for i in shown if items[i].status is FillStatus.REVIEW] or \
           [i for i, it in enumerate(items) if it.status is FillStatus.REVIEW]
