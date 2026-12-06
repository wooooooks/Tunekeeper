"""iTunes Search API (미국 스토어). 한국 스토어(KR)는 음원을 팔지 않아 결과가 0건이다."""
from __future__ import annotations

import re
import urllib.parse

from tunekeeper.domain.fill import Candidate
from tunekeeper.online.http import Fetcher, Throttle, get_json, urllib_fetch

SEARCH_URL = "https://itunes.apple.com/search"
COUNTRY = "US"
INTERVAL = 3.0          # 공개 한도(분당 약 20회)를 넘지 않게
ART_SIZE = "600x600bb"
_ALBUM_TAIL = re.compile(r"\s+-\s+(Single|EP)$", re.I)


def clean_album(name: str) -> str:
    return _ALBUM_TAIL.sub("", (name or "").strip())


def _int(v) -> int | None:
    try:
        return int(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def to_candidate(r: dict) -> Candidate:
    art = r.get("artworkUrl100") or ""
    album_artist = r.get("collectionArtistName") or ""
    return Candidate(
        title=r.get("trackName") or "", artist=r.get("artistName") or "",
        album=clean_album(r.get("collectionName") or ""), album_artist=album_artist,
        year=_int((r.get("releaseDate") or "")[:4]),
        track_number=_int(r.get("trackNumber")), track_count=_int(r.get("trackCount")),
        disc_number=_int(r.get("discNumber")), disc_count=_int(r.get("discCount")),
        genre=r.get("primaryGenreName") or "",
        artwork_url=re.sub(r"\d+x\d+bb", ART_SIZE, art) if art else "")


class ItunesSource:
    def __init__(self, fetch: Fetcher = urllib_fetch, throttle: Throttle | None = None):
        self.fetch = fetch
        self.throttle = throttle or Throttle(INTERVAL)

    def search(self, term: str, limit: int = 10) -> list[Candidate]:
        q = urllib.parse.urlencode({"term": term, "media": "music", "entity": "song",
                                    "country": COUNTRY, "limit": limit})
        self.throttle.wait()
        data = get_json(self.fetch, f"{SEARCH_URL}?{q}")
        return [to_candidate(r) for r in data.get("results", []) if r.get("kind", "song") == "song"]

    def artwork(self, url: str) -> bytes:
        return self.fetch(url)   # 이미지 서버(mzstatic)는 검색 한도와 별개

    def preview(self, url: str, size: int) -> bytes:
        """같은 이미지를 작은 PNG 로 받는다 (tkinter 는 JPEG 를 표시하지 못함)."""
        return self.fetch(re.sub(r"\d+x\d+bb\.\w+$", f"{size}x{size}bb.png", url))
