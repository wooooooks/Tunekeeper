"""5단계 정보 채우기: 파일명 분석, 후보 판정, 검색 소스(가짜 HTTP), 아트/가사 태그, 되돌리기, 서비스."""
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from mutagen.id3 import APIC, ID3, TIT2, TPE1, USLT

from tunekeeper.app import fill_service
from tunekeeper.app.fill_service import FillService, FillTarget, read_item, scan_folder
from tunekeeper.domain.errors import OnlineError, RateLimitedError
from tunekeeper.domain.fill import (Candidate, FillStatus, LyricsHit, artist_alias, compose, guess_from_filename,
                                    judge, lyrics_link, pick_lyrics, same_lyrics)
from tunekeeper.domain.tags import TagMode, TagValues
from tunekeeper.online.http import Throttle, get_json
from tunekeeper.online.itunes import ItunesSource, clean_album, to_candidate
from tunekeeper.online.lrclib import LrclibSource
from tunekeeper.storage import naming, tagging
from tunekeeper.storage.undo_store import UndoRecord, list_records
from tests.test_storage import make_mp3

JPEG = b"\xff\xd8\xff\xe0" + b"jpegdata" * 50
JPEG2 = b"\xff\xd8\xff\xe0" + b"other" * 40
PNG = b"\x89PNG\r\n\x1a\n" + b"png" * 30


def itunes_row(title, artist, album, year="2017", n=1, total=1, genre="K-Pop", **extra):
    return {"kind": "song", "trackName": title, "artistName": artist, "collectionName": album,
            "releaseDate": f"{year}-03-24T12:00:00Z", "trackNumber": n, "trackCount": total,
            "discNumber": 1, "discCount": 1, "primaryGenreName": genre,
            "artworkUrl100": "https://is1.mzstatic.com/x/100x100bb.jpg", **extra}


class FakeHttp:
    """URL → 응답. 검색어별 결과를 돌려주고 요청 기록을 남긴다."""

    def __init__(self, itunes=None, lrclib=None, art=JPEG, fail=None):
        self.itunes, self.lrclib, self.art, self.fail = itunes or {}, lrclib or {}, art, fail or []
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if self.fail:
            exc = self.fail.pop(0)
            if exc:
                raise exc
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if "itunes.apple.com" in url:
            return json.dumps({"results": self.itunes.get(q["term"], [])}).encode()
        if "lrclib.net" in url:
            return json.dumps(self.lrclib.get((q["track_name"], q.get("artist_name", "")), [])).encode()
        if "mzstatic" in url:
            if isinstance(self.art, Exception):
                raise self.art
            return self.art
        raise AssertionError(url)


def no_wait():
    return Throttle(0, sleep=lambda s: None)


def service(http, waits=(0.0,)):
    return FillService(ItunesSource(http, no_wait()), LrclibSource(http, no_wait()),
                       retry_waits=waits, sleep=lambda s: None)


BAM = itunes_row("Through the Night", "IU", "Through the Night - Single")
BAM_INST = itunes_row("Through the Night (Inst.)", "IU", "Through the Night")
SHUT = itunes_row("Shut Down", "BLACKPINK", "BORN PINK", "2022", 2, 8)
BAM_LYRICS = [{"trackName": "Through the Night (밤편지)", "artistName": "IU (아이유)",
               "plainLyrics": "이 밤 그날의 반딧불을\n당신의 창 가까이 보낼게요", "instrumental": False}]


class FilenameTest(unittest.TestCase):
    def test_cases(self):
        cases = {
            "BLACKPINK - 'Shut Down' M_V": ("BLACKPINK", "Shut Down"),
            "아이유(IU) - 밤편지 [Lyrics]": ("아이유", "밤편지"),
            "Brown Eyes 벌써 일년 (가사)": ("", "Brown Eyes 벌써 일년"),
            "aespa 에스파 'Supernova' MV": ("aespa", "Supernova"),
            "NewJeans 'How Sweet' Official MV": ("NewJeans", "How Sweet"),
            "DAY6 - 한 페이지가 될 수 있게": ("DAY6", "한 페이지가 될 수 있게"),
            "[MV] IU(아이유) _ Love wins all": ("IU", "Love wins all"),
            "Ed Sheeran - Shape of You (Official Music Video)": ("Ed Sheeran", "Shape of You"),
            "잔나비 - 주저하는 연인들을 위해 (Lyrics)": ("잔나비", "주저하는 연인들을 위해"),
            "IU_Blueming": ("", "IU Blueming"),
        }
        for stem, want in cases.items():
            self.assertEqual(guess_from_filename(stem), want, stem)


class JudgeTest(unittest.TestCase):
    def c(self, row):
        return to_candidate(row)

    def test_exact_match_is_auto(self):
        j = judge("Shut Down", "BLACKPINK", [self.c(BAM), self.c(SHUT)])
        self.assertEqual((j.status, j.index), (FillStatus.AUTO, 1))

    def test_hangul_vs_english_needs_review_and_skips_variants(self):
        j = judge("밤편지", "아이유", [self.c(BAM_INST), self.c(BAM)])
        self.assertEqual((j.status, j.index), (FillStatus.REVIEW, 1))
        self.assertIn("영어(Through the Night)", j.reason)

    def test_title_with_original_in_parentheses_matches(self):
        c = Candidate("Through the Night (밤편지)", "아이유")
        self.assertEqual(judge("밤편지", "아이유", [c]).status, FillStatus.AUTO)

    def test_swapped_file_name(self):
        j = judge("아이유", "좋은 날", [Candidate("좋은 날", "아이유")])
        self.assertTrue(j.swapped)
        self.assertEqual(j.status, FillStatus.AUTO)

    def test_combined_file_name(self):
        j = judge("Brown Eyes 벌써 일년", "", [Candidate("벌써 일년", "Brown Eyes")])
        self.assertTrue(j.from_combined)
        self.assertEqual(j.status, FillStatus.AUTO)

    def test_not_found(self):
        self.assertEqual(judge("x", "y", []).status, FillStatus.NOT_FOUND)


class ComposeTest(unittest.TestCase):
    def test_keep_mine_vs_search(self):
        c = to_candidate(BAM)
        mine = compose("밤편지", "아이유", c, keep_mine=True)
        self.assertEqual((mine.title, mine.artist, mine.album_artist, mine.album, mine.year, mine.genre),
                         ("밤편지", "아이유", "아이유", "Through the Night", 2017, "K-Pop"))
        theirs = compose("밤편지", "아이유", c, keep_mine=False)
        self.assertEqual((theirs.title, theirs.artist, theirs.album_artist), ("Through the Night", "IU", "IU"))

    def test_compilation_album_artist_kept(self):
        c = to_candidate(itunes_row("A", "B", "Hits", collectionArtistName="Various Artists"))
        self.assertEqual(compose("A", "비", c, True).album_artist, "Various Artists")

    def test_empty_mine_uses_search(self):
        v = compose("", "", to_candidate(SHUT), True)
        self.assertEqual((v.title, v.artist), ("Shut Down", "BLACKPINK"))


class SourceTest(unittest.TestCase):
    def test_itunes_parsing(self):
        self.assertEqual(clean_album("Through the Night - Single"), "Through the Night")
        self.assertEqual(clean_album("How Sweet - EP"), "How Sweet")
        self.assertEqual(clean_album("Armageddon - The 1st Album"), "Armageddon - The 1st Album")
        c = to_candidate(SHUT)
        self.assertEqual((c.album, c.year, c.track_number, c.track_count, c.disc_number), ("BORN PINK", 2022, 2, 8, 1))
        self.assertTrue(c.artwork_url.endswith("600x600bb.jpg"))

    def test_itunes_request_uses_us_store_and_sends_only_term(self):
        http = FakeHttp(itunes={"BLACKPINK Shut Down": [SHUT]})
        r = ItunesSource(http, no_wait()).search("BLACKPINK Shut Down")
        self.assertEqual(r[0].title, "Shut Down")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(http.urls[0]).query))
        self.assertEqual(set(q), {"term", "media", "entity", "country", "limit"})
        self.assertEqual(q["country"], "US")

    def test_lrclib_and_pick(self):
        http = FakeHttp(lrclib={("밤편지", "IU"): [{"trackName": "x", "artistName": "Cover", "plainLyrics": "a"},
                                                  {"trackName": "x", "artistName": "IU", "plainLyrics": ""},
                                                  {"trackName": "x", "artistName": "IU (아이유)", "plainLyrics": "가사"}]})
        hits = LrclibSource(http, no_wait()).search("밤편지", "IU")
        self.assertEqual(pick_lyrics(hits, ["아이유", "IU"]).text, "가사")
        self.assertIsNone(pick_lyrics([LyricsHit("a", "b", "", False)], ["b"]))

    def test_throttle(self):
        t, slept = [0.0], []
        th = Throttle(3, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
        th.wait()
        t[0] += 1
        th.wait()
        self.assertEqual(slept, [2.0])

    def test_bad_json(self):
        with self.assertRaises(OnlineError):
            get_json(lambda u: b"<html>", "x")


class TmpDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class ArtLyricsTagTest(TmpDir):
    def test_art_replaced_and_lyrics_kept_unless_replace(self):
        id3 = ID3()
        id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="a", data=JPEG2))
        id3.add(APIC(encoding=3, mime="image/jpeg", type=4, desc="b", data=JPEG2))
        id3.add(USLT(encoding=3, lang="kor", desc="", text="내 가사"))
        p = make_mp3(self.dir / "a.mp3", id3)
        ch = tagging.apply_tags(p, TagValues(), TagMode.UNIFY, art=PNG, lyrics="새 가사")
        self.assertEqual([c.field for c in ch], ["앨범 아트"])
        tags = ID3(p)
        self.assertEqual(len(tags.getall("APIC")), 1)
        self.assertEqual(tags.getall("APIC")[0].mime, "image/png")
        self.assertEqual(tagging.read_lyrics(p), "내 가사")
        ch = tagging.apply_tags(p, TagValues(), TagMode.UNIFY, art=PNG, lyrics="새 가사", replace_lyrics=True)
        self.assertEqual([c.field for c in ch], ["가사"])     # 같은 아트는 다시 쓰지 않음
        self.assertEqual(tagging.read_lyrics(p), "새 가사")
        self.assertEqual(tagging.read_art(p), PNG)

    def test_lyrics_added_when_missing(self):
        p = make_mp3(self.dir / "b.mp3")
        ch = tagging.apply_tags(p, TagValues(title="t"), TagMode.FILL_EMPTY, lyrics="줄1\n\n줄2")
        self.assertIn("가사: '' → '2줄'", [str(c) for c in ch])
        self.assertEqual(ID3(p).version, (2, 3, 0))


    def test_art_written_in_iphone_format_and_old_format_rewritten(self):
        id3 = ID3()
        id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=JPEG))   # 예전 방식(UTF-16)
        p = make_mp3(self.dir / "c.mp3", id3)
        ch = tagging.apply_tags(p, TagValues(), TagMode.FILL_EMPTY, art=JPEG)
        self.assertEqual([str(c) for c in ch], ["앨범 아트: '있음' → '아이폰용 형식으로 다시 기록'"])
        frame = ID3(p).getall("APIC")[0]
        self.assertEqual((int(frame.encoding), frame.desc, frame.type), (0, "", 3))
        self.assertNotIn(b"image/jpeg\x00\x03\xff\xfe", p.read_bytes())       # 빈 설명에 BOM 없음
        self.assertEqual(tagging.apply_tags(p, TagValues(), TagMode.FILL_EMPTY, art=JPEG), [])
        self.assertEqual(tagging.read_art(p), JPEG)


class RenameTest(TmpDir):
    def test_collision_and_case_only(self):
        a = make_mp3(self.dir / "x.mp3")
        make_mp3(self.dir / "IU - 밤편지.mp3")
        self.assertEqual(naming.rename_in_folder(a, naming.flat_stem("IU", "밤편지", "x")).name, "IU - 밤편지 (2).mp3")
        b = make_mp3(self.dir / "abc.MP3")
        self.assertEqual(naming.rename_in_folder(b, "ABC").name, "ABC.mp3")
        self.assertEqual(naming.flat_stem("", "", "원래"), "원래")
        self.assertEqual(naming.flat_stem("A/B", "C?", "x"), "A_B - C_")


class UndoTest(TmpDir):
    def test_restore_tags_art_lyrics_and_name(self):
        id3 = ID3()
        id3.add(TIT2(encoding=3, text=["원래 곡명"]))
        id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=JPEG2))
        id3.add(USLT(encoding=3, lang="eng", desc="", text="원래 가사"))
        p = make_mp3(self.dir / "song.mp3", id3, v2_version=4, id3v1=True)
        rec = UndoRecord.create(self.dir / "undo")
        e = rec.snapshot(p)
        tagging.apply_tags(p, TagValues(title="새 곡명", artist="새 가수"), TagMode.UNIFY, art=JPEG, lyrics="x",
                           replace_lyrics=True)
        rec.commit(e, p)
        new = naming.rename_in_folder(p, "새 가수 - 새 곡명")
        rec.commit_rename(e, new)

        again = UndoRecord(list_records(self.dir / "undo")[0])   # 프로그램을 다시 켠 것처럼 기록을 읽음
        self.assertEqual(again.restore(), (1, []))
        self.assertTrue(p.exists())
        self.assertFalse(new.exists())
        tags = ID3(p)
        self.assertEqual(str(tags["TIT2"]), "원래 곡명")
        self.assertNotIn("TPE1", tags)
        self.assertEqual(tagging.read_art(p), JPEG2)
        self.assertEqual(tagging.read_lyrics(p), "원래 가사")
        self.assertEqual(tags.version, (2, 4, 0))
        self.assertEqual(p.read_bytes()[-128:-125], b"TAG")

    def test_untagged_file_restored_to_no_tag(self):
        p = make_mp3(self.dir / "plain.mp3")
        rec = UndoRecord.create(self.dir / "undo")
        e = rec.snapshot(p)
        tagging.apply_tags(p, TagValues(title="t"), TagMode.UNIFY, art=JPEG)
        rec.commit(e, p)
        rec.restore()
        self.assertEqual(p.read_bytes(), make_mp3(self.dir / "ref.mp3").read_bytes())

    def _saved_record(self, names, root=None, stamp=None):
        from datetime import datetime
        rec = UndoRecord.create(root or self.dir / "undo", stamp)
        paths = []
        for n in names:
            p = self.dir / n
            if not p.exists():
                tagged(p, f"원래 {n}", "가수")
            e = rec.snapshot(p)
            tagging.apply_tags(p, TagValues(title=f"새 {n}"), TagMode.UNIFY)
            rec.commit(e, p)
            paths.append(p)
        return rec, paths

    def test_restore_selected_marks_restored_once(self):
        rec, (a, b) = self._saved_record(["a.mp3", "b.mp3"])
        self.assertEqual(rec.restore([1]), (1, []))
        self.assertEqual((tagging.read_tags(a)["곡명"], tagging.read_tags(b)["곡명"]), ("새 a.mp3", "원래 b.mp3"))
        again = UndoRecord(rec.folder)
        self.assertEqual(([e.restored for e in again.entries], again.remaining), ([False, True], 1))
        tagging.apply_tags(b, TagValues(title="나중 값"), TagMode.UNIFY)
        self.assertEqual(again.restore(), (1, []))                      # 남은 a만, b는 두 번 덮지 않음
        self.assertEqual((tagging.read_tags(a)["곡명"], tagging.read_tags(b)["곡명"]), ("원래 a.mp3", "나중 값"))
        self.assertEqual(again.remaining, 0)

    def test_old_manifest_without_restored_and_later_records(self):
        import json
        from datetime import datetime
        from tunekeeper.storage.undo_store import MANIFEST, later_records
        rec1, (a,) = self._saved_record(["a.mp3"], stamp=datetime(2026, 12, 6, 10, 0, 0))
        mf = rec1.folder / MANIFEST
        data = json.loads(mf.read_text(encoding="utf-8"))
        for e in data["entries"]:
            e.pop("restored")
            e["future_key"] = 1                                          # 모르는 항목은 무시
        mf.write_text(json.dumps(data), encoding="utf-8")
        old = UndoRecord(rec1.folder)
        self.assertEqual(old.remaining, 1)
        rec2, _ = self._saved_record(["a.mp3"], stamp=datetime(2026, 12, 6, 11, 0, 0))
        self.assertEqual(later_records(self.dir / "undo", rec1.folder, old.entries[0]), [rec2.folder])
        self.assertEqual(later_records(self.dir / "undo", rec2.folder, rec2.entries[0]), [])
        rec2.restore()
        self.assertEqual(later_records(self.dir / "undo", rec1.folder, old.entries[0]), [])

    def test_undo_items_only_that_song(self):
        music = self.dir / "m"
        music.mkdir()
        tagged(music / "x.mp3", "x곡", "가수")
        tagged(music / "y.mp3", "y곡", "가수")
        target = scan_folder(music)
        svc = service(FakeHttp())
        for it in target.items:
            svc.confirm(it, TagValues(title=f"새 {it.query_title}", artist="가수"))
        svc.save(target, target.items, self.dir / "undo")
        x, y = target.items
        out = fill_service.undo_items([y])
        self.assertEqual((out.done, out.errors), (1, []))
        self.assertEqual([Path(c).name for c, _ in out.restored], ["가수 - 새 y곡.mp3"])
        self.assertEqual(sorted(p.name for p in music.glob("*.mp3")), ["y.mp3", "가수 - 새 x곡.mp3"])
        self.assertEqual(fill_service.record_remaining(y.undo_ref[0]), (1, 2))


def tagged(path, title="", artist=""):
    id3 = ID3()
    if title:
        id3.add(TIT2(encoding=3, text=[title]))
    if artist:
        id3.add(TPE1(encoding=3, text=[artist]))
    return make_mp3(path, id3 if (title or artist) else None)


class FillServiceTest(TmpDir):
    def setUp(self):
        super().setUp()
        self.music = self.dir / "new"
        self.music.mkdir()
        self.undo = self.dir / "undo"
        self.http = FakeHttp(
            itunes={"BLACKPINK Shut Down": [SHUT], "아이유 밤편지": [BAM_INST, BAM], "아무개 없는곡": [],
                    "없는곡": []},
            lrclib={("밤편지", "아이유"): [], ("밤편지", "IU"): BAM_LYRICS})
        tagged(self.music / "BLACKPINK - 'Shut Down' M_V.mp3")   # 태그 없음 → 파일명에서 추정
        tagged(self.music / "track01.mp3", "밤편지", "아이유")
        tagged(self.music / "아무개 - 없는곡.mp3")

    def scan(self):
        return scan_folder(self.music)

    def test_find_all_and_save_with_rename_and_undo(self):
        target = self.scan()
        self.assertFalse(target.is_backup)
        svc = service(self.http)
        seen = []
        self.assertTrue(svc.find_all(target.items, on_progress=lambda n, t, i: seen.append((n, t))))
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])
        by = {i.query_title: i for i in target.items}
        shut, bam, none = by["Shut Down"], by["밤편지"], by["없는곡"]
        self.assertEqual((shut.status, shut.checked, shut.values.album), (FillStatus.AUTO, True, "BORN PINK"))
        self.assertTrue(bam.from_filename is False and bam.status is FillStatus.AUTO and bam.checked)
        self.assertIn("가사 DB", bam.reason)                                # 밤편지 = Through the Night
        self.assertEqual(bam.candidate.title, "Through the Night")          # 변형(Inst.) 대신 원곡
        self.assertEqual((bam.values.title, bam.values.artist, bam.values.album), ("밤편지", "아이유", "Through the Night"))
        self.assertEqual(bam.lyrics_source, "LRCLIB")                       # IU 로 다시 찾음
        self.assertEqual(none.status, FillStatus.NOT_FOUND)

        svc.confirm(bam)
        res = svc.save(target, target.items, self.undo)
        self.assertEqual(len(res.saved), 2)
        self.assertEqual(res.failed, [])
        names = sorted(p.name for p in self.music.glob("*.mp3"))
        self.assertEqual(names, ["BLACKPINK - Shut Down.mp3", "아무개 - 없는곡.mp3", "아이유 - 밤편지.mp3"])
        p = self.music / "아이유 - 밤편지.mp3"
        self.assertEqual(tagging.read_tags(p)["앨범"], "Through the Night")
        self.assertEqual(tagging.read_art(p), JPEG)
        self.assertIn("반딧불", tagging.read_lyrics(p))
        self.assertEqual(bam.status, FillStatus.SAVED)

        done, errors = fill_service.undo(fill_service.undo_records(self.undo)[0])
        self.assertEqual((done, errors), (2, []))
        names = sorted(p.name for p in self.music.glob("*.mp3"))
        self.assertEqual(names, ["BLACKPINK - 'Shut Down' M_V.mp3", "track01.mp3", "아무개 - 없는곡.mp3"])
        self.assertIsNone(tagging.read_art(self.music / "track01.mp3"))

    def test_backup_folder_fills_empty_only_and_never_renames(self):
        (self.music / ".tunekeeper").mkdir()
        tagged(self.music / "sub.mp3", "Shut Down", "BLACKPINK")
        target = scan_folder(self.music)
        self.assertTrue(target.is_backup)
        self.assertEqual(target.tag_mode, TagMode.FILL_EMPTY)
        svc = service(self.http)
        item = next(i for i in target.items if i.name == "track01.mp3")
        svc.lookup(item, keep_mine=False)          # 검색 결과로 → 그래도 기존 곡명은 유지돼야 함
        svc.confirm(item)
        svc.save(target, [item], self.undo, rename=True)
        p = self.music / "track01.mp3"
        self.assertTrue(p.exists())
        t = tagging.read_tags(p)
        self.assertEqual((t["곡명"], t["앨범"]), ("밤편지", "Through the Night"))
        self.assertEqual(tagging.read_art(p), JPEG)                         # 아트는 덮어씀

    def test_record_folder_is_skipped(self):
        (self.music / ".tunekeeper").mkdir()
        make_mp3(self.music / ".tunekeeper" / "hidden.mp3")
        self.assertNotIn("hidden.mp3", [i.name for i in scan_folder(self.music).items])

    def test_rate_limit_retry_then_error(self):
        http = FakeHttp(itunes={"BLACKPINK Shut Down": [SHUT]}, fail=[RateLimitedError(), None])
        item = read_item(self.music / "BLACKPINK - 'Shut Down' M_V.mp3")
        service(http).lookup(item, want_lyrics=False)
        self.assertEqual(item.status, FillStatus.AUTO)
        http = FakeHttp(fail=[RateLimitedError(), RateLimitedError()])
        service(http).lookup(item, want_lyrics=False)
        self.assertEqual(item.status, FillStatus.ERROR)
        http = FakeHttp(fail=[OnlineError("끊김")])
        service(http).lookup(item, want_lyrics=False)
        self.assertEqual(item.status, FillStatus.ERROR)
        self.assertIn("끊김", item.reason)

    def test_cancel(self):
        svc = service(self.http)
        target = self.scan()
        svc.cancel.set()
        self.assertFalse(svc.find_all(target.items))
        self.assertTrue(all(i.status is FillStatus.PENDING for i in target.items))

    def test_edited_lyrics_overwrite_and_art_failure_still_saves(self):
        id3 = ID3()
        id3.add(TIT2(encoding=3, text=["Shut Down"]))
        id3.add(TPE1(encoding=3, text=["BLACKPINK"]))
        id3.add(USLT(encoding=3, lang="kor", desc="", text="옛 가사"))
        p = make_mp3(self.music / "bp.mp3", id3)
        http = FakeHttp(itunes={"BLACKPINK Shut Down": [SHUT]}, art=OnlineError("x"))
        svc = service(http)
        item = read_item(p)
        svc.lookup(item, want_lyrics=False)
        svc.set_lyrics(item, "붙여넣은 가사")
        res = svc.save(FillTarget(self.music, False, [item]), [item], self.undo, rename=False)
        self.assertEqual(tagging.read_lyrics(p), "붙여넣은 가사")
        self.assertIsNone(tagging.read_art(p))
        self.assertIn("받기 실패", " ".join(str(c) for c in res.saved[0][1]))

    def test_failed_file_keeps_original(self):
        p = tagged(self.music / "lock.mp3", "Shut Down", "BLACKPINK")
        svc = service(FakeHttp(itunes={"BLACKPINK Shut Down": [SHUT]}))
        item = read_item(p)
        svc.lookup(item, want_lyrics=False)
        before = p.read_bytes()
        orig = tagging.apply_tags

        def boom(*a, **k):
            raise PermissionError("다른 프로그램이 사용 중")
        tagging.apply_tags = boom
        try:
            res = svc.save(FillTarget(self.music, False, [item]), [item], self.undo)
        finally:
            tagging.apply_tags = orig
        self.assertEqual(res.failed[0][0], "lock.mp3")
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(item.status, FillStatus.AUTO)

    def test_choose_and_manual_search(self):
        svc = service(self.http)
        item = read_item(self.music / "track01.mp3")
        svc.lookup(item)
        svc.choose(item, 1)
        self.assertEqual(item.candidate.title, "Through the Night (Inst.)")
        svc.manual_search(item, "BLACKPINK Shut Down", want_lyrics=False)
        self.assertEqual(item.status, FillStatus.REVIEW)
        self.assertEqual(item.candidate.title, "Shut Down")


class YoutubeTagsAndVerifyTest(TmpDir):
    def youtube_file(self, name, channel, video_title):
        id3 = ID3()
        id3.add(TPE1(encoding=3, text=[channel]))
        from mutagen.id3 import TALB
        id3.add(TALB(encoding=3, text=[video_title]))
        return make_mp3(self.dir / name, id3)

    def test_channel_name_ignored_and_file_name_used(self):
        p = self.youtube_file("RESCENE(리센느) - Deja Vu.mp3", "에딩", "RESCENE(리센느) - Deja Vu [가사/Lyrics]")
        it = read_item(p)
        self.assertEqual((it.query_artist, it.query_title, it.untrusted_tags), ("RESCENE", "Deja Vu", True))
        trusted = read_item(tagged(self.dir / "x.mp3", "Deja Vu", "리센느"))
        self.assertEqual((trusted.query_artist, trusted.untrusted_tags), ("리센느", False))

    def test_video_title_album_cleared_when_not_found(self):
        p = self.youtube_file("아무개 - 없는곡.mp3", "채널", "아무개 - 없는곡 [가사]")
        svc = service(FakeHttp(itunes={"아무개 없는곡": [], "없는곡": []}))
        it = read_item(p)
        svc.lookup(it, want_lyrics=False)
        self.assertEqual(it.status, FillStatus.NOT_FOUND)
        svc.confirm(it, TagValues(title="없는곡", artist="아무개"))
        svc.save(FillTarget(self.dir, False, [it]), [it], self.dir / "undo", rename=False)
        t = tagging.read_tags(p)
        self.assertEqual((t["곡명"], t["아티스트"], t["앨범"]), ("없는곡", "아무개", ""))

    def test_same_artist_same_lyrics_is_auto(self):
        day6 = itunes_row("Time of Our Life", "DAY6", "The Book of Us : Gravity - EP", "2019", 2, 6)
        text = "하루하루가 그렇게 지나가고 너와 함께한 시간들이 한 페이지가 될 수 있게 노래해"
        http = FakeHttp(itunes={"DAY6 한 페이지가 될 수 있게": [day6]},
                        lrclib={("한 페이지가 될 수 있게", "DAY6"): [{"trackName": "한 페이지가 될 수 있게",
                                                                  "artistName": "DAY6", "plainLyrics": text}],
                                ("Time of Our Life", "DAY6"): [{"trackName": "Time of Our Life",
                                                               "artistName": "DAY6", "plainLyrics": text}]})
        it = read_item(tagged(self.dir / "d.mp3", "한 페이지가 될 수 있게", "DAY6"))
        service(http).lookup(it)
        self.assertEqual((it.status, it.checked), (FillStatus.AUTO, True))
        self.assertEqual(it.values.title, "한 페이지가 될 수 있게")
        self.assertEqual(it.lyrics, text)

    def test_swapped_file_name_fixed_by_lyrics_db(self):
        good = itunes_row("Good Day", "IU", "Real", "2010", 3, 7)
        http = FakeHttp(itunes={"좋은날 아이유": [good]},
                        lrclib={("좋은날", "IU"): [{"trackName": "Good day (좋은날)", "artistName": "IU",
                                                  "plainLyrics": "어쩜 이렇게 하늘은 더 파란 건지"}]})
        it = read_item(tagged(self.dir / "g.mp3", "아이유", "좋은날"))     # 곡명/아티스트가 뒤바뀐 태그
        service(http).lookup(it)
        self.assertEqual(it.status, FillStatus.AUTO)
        self.assertEqual((it.values.title, it.values.artist), ("좋은날", "아이유"))

    def test_different_song_stays_review(self):
        other = itunes_row("With", "RESCENE", "PULSE", "2026", 2, 5)
        http = FakeHttp(itunes={"RESCENE Deja Vu": [other]},
                        lrclib={("Deja Vu", "RESCENE"): [{"trackName": "Deja Vu", "artistName": "RESCENE",
                                                         "plainLyrics": "햇살 젖은 바람 잠이 든 오후의 이야기 " * 3}],
                                ("With", "RESCENE"): [{"trackName": "With", "artistName": "RESCENE",
                                                      "plainLyrics": "전혀 다른 노래의 가사가 여기에 들어 있습니다 " * 3}]})
        it = read_item(tagged(self.dir / "r.mp3", "Deja Vu", "RESCENE"))
        service(http).lookup(it, want_lyrics=False)
        self.assertEqual((it.status, it.checked), (FillStatus.REVIEW, False))

    def test_lyrics_helpers(self):
        c = to_candidate(BAM)
        hits = [LyricsHit("Through the Night (밤편지)", "IU (아이유)", "x")]
        self.assertTrue(lyrics_link("밤편지", c, hits))
        self.assertFalse(lyrics_link("좋은 날", c, hits))
        self.assertTrue(artist_alias("아이유", "IU", hits))
        self.assertFalse(artist_alias("아이유", "IU", []))
        self.assertFalse(same_lyrics([LyricsHit("a", "b", "짧음")], [LyricsHit("a", "b", "짧음")]))


def with_lyrics(path, title, artist, lyrics, album=""):
    from mutagen.id3 import TALB
    id3 = ID3()
    id3.add(TIT2(encoding=3, text=[title]))
    id3.add(TPE1(encoding=3, text=[artist]))
    if album:
        id3.add(TALB(encoding=3, text=[album]))
    id3.add(USLT(encoding=3, lang="kor", desc="", text=lyrics))
    return make_mp3(path, id3)


class LyricsChoiceTest(TmpDir):
    """기존 가사 / 가져온 가사 / 직접 고친 가사 중 무엇이 저장되는지."""

    OLD = "옛 줄1\r옛 줄2\r옛 줄3"                     # 옛 맥 줄바꿈(CR)

    def setUp(self):
        super().setUp()
        self.music = self.dir / "backup"
        self.music.mkdir()
        (self.music / ".tunekeeper").mkdir()
        self.undo = self.dir / "undo"
        with_lyrics(self.music / "bam.mp3", "밤편지", "아이유", self.OLD)
        self.http = FakeHttp(itunes={"아이유 밤편지": [BAM]}, lrclib={("밤편지", "아이유"): BAM_LYRICS})

    def item(self):
        target = scan_folder(self.music)
        return target, target.items[0]

    def test_kinds_and_what_is_written(self):
        _, it = self.item()
        self.assertEqual(it.lyrics_kind, "기존")
        self.assertEqual(it.lyrics_to_write(True), (None, False))
        it.lyrics = "가져온"
        self.assertEqual(it.lyrics_kind, "기존")                     # 기본은 기존 유지
        it.use_fetched = True
        self.assertEqual((it.lyrics_kind, it.lyrics_to_write(True)), ("교체", ("가져온", True)))
        self.assertEqual(it.lyrics_to_write(False), (None, False))   # '가사 넣기' 꺼짐
        FillService.set_lyrics(it, "고친 가사")
        self.assertEqual((it.lyrics_kind, it.lyrics_to_write(True)), ("직접", ("고친 가사", True)))
        FillService.clear_edited_lyrics(it)
        self.assertEqual(it.lyrics_kind, "교체")
        it.existing_lyrics, it.use_fetched = "", False                # 가사 없던 파일
        self.assertEqual((it.lyrics_kind, it.lyrics_to_write(True)), ("새로", ("가져온", False)))
        it.include_lyrics = False
        self.assertEqual((it.lyrics_kind, it.lyrics_to_write(True)), ("", (None, False)))

    def test_default_keeps_file_lyrics_untouched(self):
        target, it = self.item()
        svc = service(self.http)
        svc.lookup(it)
        self.assertIn("반딧불", it.lyrics)                           # 가져온 가사도 받아 둠
        svc.confirm(it)
        svc.save(target, [it], self.undo)
        self.assertEqual(tagging.read_lyrics(it.path), self.OLD)    # CR 줄바꿈까지 그대로

    def test_choose_fetched_replaces_and_undo_restores(self):
        target, it = self.item()
        svc = service(self.http)
        svc.lookup(it)
        it.use_fetched = True
        svc.confirm(it)
        res = svc.save(target, [it], self.undo)
        self.assertIn("반딧불", tagging.read_lyrics(it.path))
        self.assertIn("가사", [c.field for c in res.saved[0][1]])
        self.assertEqual((it.use_fetched, it.lyrics_kind), (False, "기존"))  # 저장 후엔 그게 기존 가사
        fill_service.undo(res.undo_folder)
        self.assertEqual(tagging.read_lyrics(it.path), self.OLD)

    def test_ensure_lyrics_searches_once(self):
        _, it = self.item()
        svc = service(self.http)
        svc.ensure_lyrics(it)
        n = len(self.http.urls)
        self.assertTrue(it.lyrics_searched)
        self.assertIn("반딧불", it.lyrics)
        svc.ensure_lyrics(it)
        self.assertEqual(len(self.http.urls), n)

    def test_display_newlines(self):
        from tunekeeper.ui.fill_model import display_lyrics
        self.assertEqual(display_lyrics("a\rb\r\nc\nd"), "a\nb\nc\nd")


class EditedFieldsTest(TmpDir):
    """백업 폴더에서 직접 고친 칸만 기존 값을 덮어쓴다."""

    def setUp(self):
        super().setUp()
        self.music = self.dir / "backup"
        self.music.mkdir()
        (self.music / ".tunekeeper").mkdir()
        self.undo = self.dir / "undo"
        with_lyrics(self.music / "a.mp3", "원래 곡명", "가수", "가사", album="원래 앨범")

    def test_only_edited_fields_overwritten(self):
        target = scan_folder(self.music)
        it = target.items[0]
        svc = service(FakeHttp())
        new = TagValues(title="새 곡명", artist="가수", album="다른 앨범", year=2020)
        svc.confirm(it, new, {"title"})
        v = fill_service.effective_values(target, it)
        self.assertEqual((v.title, v.album, v.year), ("새 곡명", "원래 앨범", 2020))
        svc.save(target, [it], self.undo)
        t = tagging.read_tags(it.path)
        self.assertEqual((t["곡명"], t["앨범"], t["연도"]), ("새 곡명", "원래 앨범", "2020"))
        self.assertEqual(it.path.name, "a.mp3")                       # 백업 폴더는 이름 유지

    def test_recompose_clears_edits_and_force_in_apply_tags(self):
        target = scan_folder(self.music)
        it = target.items[0]
        it.edited_fields = {"title"}
        FillService.recompose(it, True)
        self.assertEqual(it.edited_fields, set())
        p = it.path
        tagging.apply_tags(p, TagValues(title="X", album="Y"), TagMode.FILL_EMPTY, force={"album"})
        t = tagging.read_tags(p)
        self.assertEqual((t["곡명"], t["앨범"]), ("원래 곡명", "Y"))


def tagged_unique(path, title, artist, seed):
    """음원 부분이 곡마다 다른 파일 (지문이 겹치지 않게)."""
    tagged(path, title, artist)
    data = path.read_bytes()
    path.write_bytes(data + bytes([seed % 256]) * 64)
    return path


class SavedRegistryTest(TmpDir):
    """저장한 곡은 TuneKeeper 기록으로 알아보고 다시 찾지 않는다 (파일은 건드리지 않음)."""

    def setUp(self):
        super().setUp()
        self.music = self.dir / "new"
        self.music.mkdir()
        self.undo = self.dir / "TuneKeeper" / "undo"
        tagged_unique(self.music / "a.mp3", "곡A", "가수", 1)
        tagged_unique(self.music / "b.mp3", "곡B", "가수", 2)

    def save_a(self):
        target = scan_folder(self.music, undo_root=self.undo)
        a = next(i for i in target.items if i.name == "a.mp3")
        svc = service(FakeHttp())
        svc.confirm(a, TagValues(title="곡A", artist="가수", album="앨범"))
        svc.save(target, [a], self.undo, rename=False)
        return a

    def statuses(self):
        t = scan_folder(self.music, undo_root=self.undo)
        return {i.name: i.status for i in t.items}

    def test_saved_song_marked_and_survives_rename_and_outside_tag_edit(self):
        before = (self.music / "a.mp3").read_bytes()
        self.save_a()
        after = (self.music / "a.mp3").read_bytes()
        self.assertNotIn(b"TuneKeeper", after)                                  # 파일에 표시 안 남김
        self.assertEqual(self.statuses(), {"a.mp3": FillStatus.SAVED, "b.mp3": FillStatus.PENDING})
        (self.music / "a.mp3").rename(self.music / "가수 - 곡A.mp3")            # 탐색기에서 이름 변경
        self.assertEqual(self.statuses()["가수 - 곡A.mp3"], FillStatus.SAVED)
        tagging.apply_tags(self.music / "가수 - 곡A.mp3", TagValues(genre="Pop"), TagMode.UNIFY)  # 다른 곳에서 태그 수정
        import os, time
        p = self.music / "가수 - 곡A.mp3"
        os.utime(p, (time.time() + 5, time.time() + 5))
        self.assertEqual(self.statuses()["가수 - 곡A.mp3"], FillStatus.SAVED)
        self.assertNotEqual(before, after)

    def test_undo_removes_and_deleted_file_pruned(self):
        a = self.save_a()
        fill_service.undo_items([a])
        self.assertEqual(self.statuses()["a.mp3"], FillStatus.PENDING)
        self.save_a()
        (self.music / "a.mp3").unlink()
        self.statuses()
        reg = fill_service.open_registry(self.undo)
        self.assertEqual(reg.entries, {})

    def test_imported_from_existing_undo_records_and_purge(self):
        from datetime import datetime, timedelta
        from tunekeeper.storage.fill_registry import REGISTRY_FILE
        self.save_a()
        (self.undo.parent / REGISTRY_FILE).unlink()                             # 기능이 생기기 전 상태
        self.assertEqual(self.statuses()["a.mp3"], FillStatus.SAVED)            # 되돌리기 기록에서 가져옴
        old = UndoRecord.create(self.undo, datetime.now() - timedelta(days=4))
        old.commit(old.snapshot(self.music / "b.mp3"), self.music / "b.mp3")
        self.assertEqual(len(list_records(self.undo)), 2)
        self.assertEqual(fill_service.purge_undo(self.undo), 1)                 # 3일 지난 기록만
        self.assertEqual(len(list_records(self.undo)), 1)
        self.assertEqual(self.statuses()["a.mp3"], FillStatus.SAVED)            # 저장한 곡 목록은 그대로

    def test_find_all_skips_saved_unless_asked(self):
        self.save_a()
        t = scan_folder(self.music, undo_root=self.undo)
        http = FakeHttp()
        svc = service(http)
        svc.find_all(t.items)
        self.assertEqual(len([u for u in http.urls if "itunes" in u]), 2)       # b만 (곡명만으로 한 번 더)
        n = len(http.urls)
        svc.find_all([i for i in t.items if i.name == "a.mp3"], include_saved=True)
        self.assertGreater(len(http.urls), n)

    def test_file_values_for_reopen(self):
        self.save_a()
        a = next(i for i in scan_folder(self.music, undo_root=self.undo).items if i.name == "a.mp3")
        v = fill_service.file_values(a)
        self.assertEqual((v.title, v.artist, v.album), ("곡A", "가수", "앨범"))


class PastedArtTest(TmpDir):
    def test_custom_art_wins_and_is_iphone_format(self):
        music = self.dir / "m"
        music.mkdir()
        tagged(music / "a.mp3", "곡", "가수")
        target = scan_folder(music)
        it = target.items[0]
        svc = service(FakeHttp())
        svc.set_custom_art(it, JPEG2, b"png")
        it.art_url = "https://is1.mzstatic.com/x/100x100bb.jpg"     # 검색 아트보다 붙여넣은 이미지가 우선
        svc.confirm(it)
        svc.save(target, [it], self.dir / "undo", rename=False)
        frame = ID3(it.path).getall("APIC")[0]
        self.assertEqual((bytes(frame.data), int(frame.encoding)), (JPEG2, 0))

    def test_convert_clipboard_image(self):
        from PIL import Image
        from tunekeeper.desktop import clipboard_image as ci
        from tunekeeper.domain.errors import ArtImageError
        img = Image.new("RGBA", (1200, 800), (255, 0, 0, 128))
        jpeg, png = ci.convert(img, 140)
        self.assertEqual(jpeg[:3], b"\xff\xd8\xff")
        self.assertEqual(png[:4], b"\x89PNG")
        with Image.open(__import__("io").BytesIO(jpeg)) as out:
            self.assertEqual(out.size, (600, 400))
        with self.assertRaises(ArtImageError):
            ci.convert(Image.new("RGB", (20, 20)), 140)

    def test_clipboard_file_list_and_empty(self):
        from unittest import mock
        from PIL import Image
        from tunekeeper.desktop import clipboard_image as ci
        from tunekeeper.domain.errors import ArtImageError
        f = self.dir / "cover.png"
        Image.new("RGB", (300, 300), (0, 0, 255)).save(f)
        with mock.patch("PIL.ImageGrab.grabclipboard", return_value=[str(f)]):
            jpeg, _ = ci.read_clipboard_art(140)
        self.assertEqual(jpeg[:3], b"\xff\xd8\xff")
        with mock.patch("PIL.ImageGrab.grabclipboard", return_value=None), self.assertRaises(ArtImageError):
            ci.read_clipboard_art(140)
        with mock.patch("PIL.ImageGrab.grabclipboard", return_value=[str(self.dir / "a.txt")]), \
                self.assertRaises(ArtImageError):
            ci.read_clipboard_art(140)


if __name__ == "__main__":
    unittest.main()
