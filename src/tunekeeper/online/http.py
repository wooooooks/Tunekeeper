"""HTTP GET 과 요청 간격 조절. 테스트에서는 Fetcher 를 가짜로 바꿔 끼운다."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Callable, Protocol

from tunekeeper.domain.errors import OnlineError, RateLimitedError

USER_AGENT = "TuneKeeper/1.0"
TIMEOUT = 20


class Fetcher(Protocol):
    def __call__(self, url: str) -> bytes: ...


def urllib_fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429, 503):
            raise RateLimitedError(f"HTTP {e.code}") from e
        raise OnlineError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        raise OnlineError(str(getattr(e, "reason", e))) from e


def get_json(fetch: Fetcher, url: str):
    data = fetch(url)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise OnlineError("응답 형식이 올바르지 않습니다") from e


class Throttle:
    """연속 요청 사이에 최소 간격을 둔다."""

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self._last: float | None = None

    def wait(self) -> None:
        now = self.clock()
        if self._last is not None and now - self._last < self.interval:
            self.sleep(self.interval - (now - self._last))
        self._last = self.clock()
