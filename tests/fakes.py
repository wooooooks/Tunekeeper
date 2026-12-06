"""테스트용 가짜 소켓과 응답 생성기."""
from __future__ import annotations

import plistlib
import sqlite3
import struct
from pathlib import Path


class FakeStream:
    """미리 넣어 둔 응답 바이트를 조금씩 돌려주고, 보낸 바이트를 기록한다."""

    def __init__(self, *responses: bytes, recv_limit: int = 7):
        self._buf = bytearray(b"".join(responses))
        self.sent = bytearray()
        self.closed = False
        self._recv_limit = recv_limit  # 일부러 잘게 돌려줘서 recv_exact 의 이어 받기를 검증

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, n: int) -> bytes:
        n = min(n, self._recv_limit, len(self._buf))
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def close(self) -> None:
        self.closed = True


def mux_reply(message: dict, tag: int = 1) -> bytes:
    payload = plistlib.dumps(message)
    return struct.pack("<IIII", 16 + len(payload), 1, 8, tag) + payload


def lockdown_reply(message: dict) -> bytes:
    payload = plistlib.dumps(message)
    return struct.pack(">I", len(payload)) + payload


def afc_reply(op: int, body: bytes = b"") -> bytes:
    length = 40 + len(body)
    return b"CFA6LPAA" + struct.pack("<QQQQ", length, length, 0, op) + body


def afc_status(code: int = 0) -> bytes:
    return afc_reply(1, struct.pack("<Q", code))


SCHEMA = """
create table item (item_pid integer primary key, media_type int, item_artist_pid int, album_pid int,
    album_artist_pid int, genre_id int, disc_number int, track_number int, base_location_id int, date_added int);
create table item_extra (item_pid integer primary key, title text, track_count int, disc_count int,
    total_time_ms int, year int, location text, file_size int);
create table item_store (item_pid integer primary key, is_subscription int);
create table item_stats (item_pid integer primary key, play_count_user int, user_rating int, date_played real);
create table item_artist (item_artist_pid integer primary key, item_artist text);
create table album (album_pid integer primary key, album text);
create table album_artist (album_artist_pid integer primary key, album_artist text);
create table genre (genre_id integer primary key, genre text);
create table base_location (base_location_id integer primary key, path text);
"""


def make_media_db(path: Path) -> Path:
    """실제 스키마의 필요한 부분만 흉내 낸 테스트 DB. 실제 음악 DB는 개인정보라 쓰지 않는다."""
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executescript("""
    insert into base_location values (0, ''), (250, 'Music/Downloads'), (3846, 'iTunes_Control/Music/F06');
    insert into item_artist values (1, '가수A'), (2, '');
    insert into album values (1, '앨범1'), (2, '');
    insert into album_artist values (1, '가수A');
    insert into genre values (1, 'K-Pop');
    -- 1: 정상 곡 / 2: 태그 정보가 빈 곡 / 3: Apple Music(파일 없음) / 4: 파일 없는 일반 곡
    -- 5: Apple Music 다운로드 영역(AFC 접근 불가) / 6: 동영상(목록 제외)
    insert into item values (1, 8, 1, 1, 1, 1, 1, 2, 3846, 804078195),
                            (2, 8, 2, 2, 0, 0, 0, 0, 3846, 0),
                            (3, 8, 1, 1, 1, 1, 1, 1, 0, 0),
                            (4, 8, 1, 1, 1, 1, 1, 3, 0, 0),
                            (5, 8, 1, 1, 1, 1, 1, 4, 250, 0),
                            (6, 1024, 1, 1, 1, 1, 0, 0, 3846, 0);
    insert into item_extra values (1, '노래1', 10, 1, 200000, 2024, 'ABCD.mp3', 5000),
                                  (2, '노래2', 0, 0, 0, 0, 'WXYZ.mp3', 3000),
                                  (3, '스트리밍곡', 0, 0, 0, 2023, '', 0),
                                  (4, '사라진곡', 0, 0, 0, 2023, '', 0),
                                  (5, '다운로드곡', 0, 0, 0, 2023, 'x.m4p', 9000),
                                  (6, '영상', 0, 0, 0, 0, 'V.mp4', 1);
    insert into item_store values (1, 0), (2, 0), (3, 1), (4, 0), (5, 1), (6, 0);
    insert into item_stats values (1, 3, 80, 817009461.5), (2, 0, 0, 0), (3, 0, 0, 0),
                                  (4, 0, 0, 0), (5, 0, 0, 0), (6, 0, 0, 0);
    """)
    con.commit()
    con.close()
    return path
