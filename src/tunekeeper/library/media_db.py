"""아이폰 음악 DB(MediaLibrary.sqlitedb) 사본을 읽어 Track 목록으로 바꾼다.

기기와 통신하지 않는다. 사본을 PC로 가져오는 일은 app 계층이 한다.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tunekeeper.domain.errors import LibraryReadError
from tunekeeper.domain.models import Availability, Track

DEVICE_DB_DIR = "/iTunes_Control/iTunes"
DB_NAME = "MediaLibrary.sqlitedb"
DB_FILES = (DB_NAME, DB_NAME + "-wal", DB_NAME + "-shm")  # WAL 내용까지 있어야 최신 상태가 된다

MEDIA_TYPE_MUSIC = 8
DEVICE_MUSIC_PREFIX = "iTunes_Control/"
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

_QUERY = """
select i.item_pid, coalesce(e.title, ''), coalesce(ar.item_artist, ''), coalesce(al.album, ''),
       coalesce(aa.album_artist, ''), coalesce(g.genre, ''), e.year,
       i.track_number, e.track_count, i.disc_number, e.disc_count, e.total_time_ms,
       coalesce(e.file_size, 0), coalesce(b.path, ''), coalesce(e.location, ''),
       coalesce(s.is_subscription, 0),
       coalesce(st.play_count_user, 0), st.user_rating, i.date_added, st.date_played
from item i
join item_extra e using (item_pid)
left join item_store s using (item_pid)
left join item_stats st using (item_pid)
left join item_artist ar on ar.item_artist_pid = i.item_artist_pid
left join album al on al.album_pid = i.album_pid
left join album_artist aa on aa.album_artist_pid = i.album_artist_pid
left join genre g on g.genre_id = i.genre_id
left join base_location b on b.base_location_id = i.base_location_id
where (i.media_type & :music) != 0
order by lower(coalesce(aa.album_artist, ar.item_artist, '')), lower(coalesce(al.album, '')),
         i.disc_number, i.track_number, lower(e.title)
"""


def apple_time(value) -> datetime | None:
    """Apple Core Data 시간(2001-01-01 기준 초) → UTC datetime. 0/None 은 없음."""
    if not value:
        return None
    return _APPLE_EPOCH + timedelta(seconds=float(value))


def _positive(value) -> int | None:
    return int(value) if value and int(value) > 0 else None


def _device_path(base: str, location: str) -> str | None:
    if not base or not location or not base.startswith(DEVICE_MUSIC_PREFIX):
        return None   # Music/Downloads 같은 영역은 AFC로 접근할 수 없다
    return f"/{base}/{location}"


def load_tracks(db_path: Path) -> list[Track]:
    if not Path(db_path).is_file():
        raise LibraryReadError(f"음악 DB 파일이 없습니다: {db_path}")
    try:
        con = sqlite3.connect(db_path)
        try:
            rows = con.execute(_QUERY, {"music": MEDIA_TYPE_MUSIC}).fetchall()
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise LibraryReadError(f"음악 DB를 읽을 수 없습니다: {e}") from e

    tracks = []
    for (pid, title, artist, album, album_artist, genre, year, track_no, track_cnt, disc_no, disc_cnt,
         duration, size, base, location, is_sub, plays, rating, added, played) in rows:
        path = _device_path(base, location)
        if path:
            availability = Availability.AVAILABLE
        elif is_sub:
            availability = Availability.APPLE_MUSIC
        else:
            availability = Availability.NO_FILE
        tracks.append(Track(
            pid=pid, title=title, artist=artist, album=album, album_artist=album_artist, genre=genre,
            year=_positive(year), track_number=_positive(track_no), track_count=_positive(track_cnt),
            disc_number=_positive(disc_no), disc_count=_positive(disc_cnt), duration_ms=_positive(duration),
            file_size=int(size), device_path=path, availability=availability,
            play_count=int(plays), rating=_positive(rating),
            date_added=apple_time(added), date_played=apple_time(played),
        ))
    return tracks
