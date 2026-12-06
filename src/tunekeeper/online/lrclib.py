"""LRCLIB 가사 검색 (lrclib.net, 키 없이 쓰는 공개 가사 DB)."""
from __future__ import annotations

import urllib.parse

from tunekeeper.domain.fill import LyricsHit
from tunekeeper.online.http import Fetcher, Throttle, get_json, urllib_fetch

SEARCH_URL = "https://lrclib.net/api/search"
INTERVAL = 1.0


class LrclibSource:
    def __init__(self, fetch: Fetcher = urllib_fetch, throttle: Throttle | None = None):
        self.fetch = fetch
        self.throttle = throttle or Throttle(INTERVAL)

    def search(self, title: str, artist: str) -> list[LyricsHit]:
        params = {"track_name": title}
        if artist:
            params["artist_name"] = artist
        self.throttle.wait()
        data = get_json(self.fetch, f"{SEARCH_URL}?{urllib.parse.urlencode(params)}")
        if not isinstance(data, list):
            return []
        return [LyricsHit(title=d.get("trackName") or "", artist=d.get("artistName") or "",
                          text=(d.get("plainLyrics") or "").strip(), instrumental=bool(d.get("instrumental")))
                for d in data]
