import tempfile
import unittest
from pathlib import Path, PurePath

from mutagen.id3 import ID3, APIC, COMM, TIT2, TPE1, TDRC, USLT

from tunekeeper.domain.errors import UnsupportedTagFormatError
from tunekeeper.domain.tags import TagMode, TagValues
from tunekeeper.storage import naming, tagging
from tunekeeper.storage.state_store import StateStore

FAKE_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 2000   # 태그 없는 MP3 비슷한 데이터


def make_mp3(path: Path, id3: ID3 | None = None, v2_version: int = 4, id3v1: bool = False) -> Path:
    path.write_bytes(FAKE_AUDIO)
    if id3 is not None:
        id3.save(path, v2_version=v2_version, v1=0)
    if id3v1:
        with open(path, "ab") as f:
            f.write(b"TAG" + b"old title".ljust(30, b"\0") + b"\0" * 95)
    return path


FULL = TagValues(title="You & Me", artist="JENNIE", album="You & Me", album_artist="JENNIE",
                 track_number=1, track_count=2, disc_number=1, disc_count=1, year=2023, genre="K-Pop")


class NamingTest(unittest.TestCase):
    def test_standard_layout(self):
        self.assertEqual(naming.relative_path(FULL, ".MP3"), PurePath("JENNIE", "You & Me", "JENNIE - You & Me.mp3"))

    def test_album_artist_folder_and_feat_in_file_name(self):
        v = TagValues(title="No Boss", artist="가수A (Feat. Dok2)", album="앨범", album_artist="가수A")
        self.assertEqual(naming.relative_path(v, ".mp3"), PurePath("가수A", "앨범", "가수A (Feat. Dok2) - No Boss.mp3"))

    def test_fallbacks(self):
        self.assertEqual(naming.relative_path(TagValues(), ".mp3", "DWBO"),
                         PurePath(naming.UNKNOWN_ARTIST, naming.UNKNOWN_ALBUM, "DWBO.mp3"))

    def test_safe_name(self):
        self.assertEqual(naming.safe_name('AC/DC: "Best"?', "x"), "AC_DC_ _Best__")
        self.assertEqual(naming.safe_name("끝에 점...  ", "x"), "끝에 점")
        self.assertEqual(naming.safe_name("CON", "x"), "CON_")
        self.assertEqual(naming.safe_name("   ", "기본"), "기본")
        self.assertEqual(len(naming.safe_name("가" * 300, "x")), naming.MAX_COMPONENT)

    def test_numbered(self):
        self.assertEqual(naming.numbered(Path("a/b - c.mp3"), 2), Path("a/b - c (2).mp3"))
        self.assertEqual(naming.numbered(Path("a/b.mp3"), 1), Path("a/b.mp3"))


class TaggingTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_untagged_file_gets_all_fields_as_v23(self):
        p = make_mp3(self.dir / "a.mp3")
        changes = tagging.apply_tags(p, FULL, TagMode.UNIFY)
        self.assertEqual({c.field for c in changes},
                         {"곡명", "아티스트", "앨범", "앨범 아티스트", "장르", "연도", "트랙 번호", "디스크 번호"})
        tags = ID3(p)
        self.assertEqual(tags.version, (2, 3, 0))
        self.assertEqual(str(tags["TIT2"]), "You & Me")
        self.assertEqual(str(tags["TRCK"]), "1/2")
        self.assertEqual(str(ID3(p, translate=False)["TYER"]), "2023")   # 파일에는 v2.3 프레임으로 저장
        self.assertTrue(p.read_bytes().endswith(FAKE_AUDIO))  # 음원 데이터는 그대로

    def test_unify_overwrites_but_keeps_lyrics_art_comment(self):
        id3 = ID3()
        id3.add(TIT2(encoding=3, text=["옛 제목"]))
        id3.add(TPE1(encoding=3, text=["JENNIE"]))
        id3.add(TDRC(encoding=3, text=["2023-10-06"]))
        id3.add(USLT(encoding=3, lang="kor", desc="", text="가사"))
        id3.add(COMM(encoding=3, lang="kor", desc="", text="메모"))
        id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=b"jpegdata"))
        p = make_mp3(self.dir / "b.mp3", id3, id3v1=True)
        changes = {c.field: (c.old, c.new) for c in tagging.apply_tags(p, FULL, TagMode.UNIFY)}
        self.assertEqual(changes["곡명"], ("옛 제목", "You & Me"))
        self.assertNotIn("아티스트", changes)     # 같은 값은 변경 아님
        self.assertNotIn("연도", changes)         # 2023-10-06 → 2023 은 같은 연도
        tags = ID3(p)
        self.assertEqual(str(tags.getall("USLT")[0]), "가사")
        self.assertEqual(str(tags.getall("COMM")[0]), "메모")
        self.assertEqual(tags.getall("APIC")[0].data, b"jpegdata")
        self.assertNotEqual(p.read_bytes()[-128:-125], b"TAG")   # ID3v1 제거

    def test_empty_db_value_keeps_existing(self):
        id3 = ID3()
        id3.add(TIT2(encoding=3, text=["파일 제목"]))
        p = make_mp3(self.dir / "c.mp3", id3, v2_version=3)
        changes = tagging.apply_tags(p, TagValues(artist="가수"), TagMode.UNIFY)
        self.assertEqual([c.field for c in changes], ["아티스트"])
        self.assertEqual(str(ID3(p)["TIT2"]), "파일 제목")

    def test_fill_empty_does_not_overwrite(self):
        id3 = ID3()
        id3.add(TIT2(encoding=3, text=["파일 제목"]))
        p = make_mp3(self.dir / "d.mp3", id3, v2_version=4)
        changes = tagging.apply_tags(p, FULL, TagMode.FILL_EMPTY)
        self.assertNotIn("곡명", [c.field for c in changes])
        self.assertEqual(str(ID3(p)["TIT2"]), "파일 제목")

    def test_unify_without_changes_still_normalizes_format(self):
        p = make_mp3(self.dir / "e.mp3")
        tagging.apply_tags(p, FULL, TagMode.UNIFY)
        before = p.read_bytes()
        self.assertEqual(tagging.apply_tags(p, FULL, TagMode.UNIFY), [])
        self.assertEqual(p.read_bytes(), before)   # 이미 v2.3 + 같은 값 → 파일을 건드리지 않음

    def test_suffix_override_for_part_files(self):
        p = make_mp3(self.dir / "f.mp3.part")
        tagging.apply_tags(p, FULL, TagMode.UNIFY, suffix=".mp3")
        self.assertEqual(tagging.read_tags(p, ".mp3")["곡명"], "You & Me")

    def test_unsupported(self):
        p = self.dir / "a.m4a"
        p.write_bytes(b"x")
        with self.assertRaises(UnsupportedTagFormatError):
            tagging.apply_tags(p, FULL, TagMode.UNIFY)


class StateStoreTest(unittest.TestCase):
    def test_roundtrip_and_owner(self):
        with tempfile.TemporaryDirectory() as td:
            s = StateStore(Path(td, "rec"))
            s.save(1, 100, "A/B/a - b.mp3", "fp")
            self.assertEqual(s.get(1).rel_path, "A/B/a - b.mp3")
            self.assertEqual(s.owner_of("a/b/A - B.MP3"), 1)   # Windows 는 대소문자 구분 안 함
            self.assertIsNone(s.get(2))
            s.close()
            s2 = StateStore(Path(td, "rec"))          # 다시 열어도 유지
            self.assertEqual(len(s2.all()), 1)
            s2.close()


if __name__ == "__main__":
    unittest.main()
