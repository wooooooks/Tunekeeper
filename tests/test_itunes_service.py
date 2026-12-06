"""아이튠즈에 넣기: 가짜 아이튠즈로 흐름을 확인한다 (실제 아이튠즈는 띄우지 않는다)."""
import base64
import tempfile
import threading
import unittest
from pathlib import Path

from tunekeeper.app import itunes_service
from tunekeeper.desktop import itunes_com
from tunekeeper.domain.errors import ItunesError
from tests.test_fill import tagged


class FakeItunes:
    def __init__(self, library=(), fail=(), lyrics=10, fatal=None, stop_after=None):
        self.library = {str(p).lower() for p in library}
        self.fail, self.lyrics, self.fatal, self.stop_after = set(fail), lyrics, fatal, stop_after
        self.received = []

    def run(self, paths, cancel=None):
        self.received = list(paths)
        if self.fatal:
            yield {"type": "fatal", "error": self.fatal}
            return
        yield {"type": "ready", "library": len(self.library)}
        for i, p in enumerate(paths):
            if self.stop_after is not None and i >= self.stop_after:
                return
            if cancel is not None and cancel.is_set():
                return
            if p.name in self.fail:
                yield {"type": "item", "path": str(p), "error": "add failed"}
                continue
            known = str(p).lower() in self.library
            self.library.add(str(p).lower())
            yield {"type": "item", "path": str(p), "added": not known,
                   "lyrics": 0 if "nolyr" in p.name else self.lyrics}
        yield {"type": "end"}


class ItunesServiceTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        (self.dir / "sub").mkdir()
        (self.dir / ".tunekeeper").mkdir()
        self.a = tagged(self.dir / "a.mp3", "A", "X")
        self.b = tagged(self.dir / "sub" / "b_nolyr.mp3", "B", "X")
        self.c = tagged(self.dir / "c.mp3", "C", "X")
        tagged(self.dir / ".tunekeeper" / "skip.mp3", "S", "X")
        (self.dir / "note.txt").write_text("x")

    def tearDown(self):
        self._td.cleanup()

    def test_adds_new_reads_existing_and_skips_record_folder(self):
        before = {p: p.read_bytes() for p in (self.a, self.b, self.c)}
        fake = FakeItunes(library=[self.a.resolve()], fail={"c.mp3"})
        seen = []
        r = itunes_service.add_to_itunes(self.dir, fake, on_progress=lambda n, t, name: seen.append((n, t, name)))
        self.assertEqual(sorted(p.name for p in fake.received), ["a.mp3", "b_nolyr.mp3", "c.mp3"])
        self.assertEqual((r.total, r.added, r.existing, r.with_lyrics, r.done), (3, 1, 1, 1, 2))
        self.assertEqual(r.failed, [("c.mp3", "add failed")])
        self.assertEqual(seen[-1][:2], (3, 3))
        self.assertEqual(before, {p: p.read_bytes() for p in before})          # 파일은 바꾸지 않는다

    def test_fatal_and_early_end_raise(self):
        with self.assertRaises(ItunesError):
            itunes_service.add_to_itunes(self.dir, FakeItunes(fatal="no iTunes"))
        with self.assertRaises(ItunesError):
            itunes_service.add_to_itunes(self.dir, FakeItunes(stop_after=1))

    def test_cancel(self):
        cancel = threading.Event()
        cancel.set()
        r = itunes_service.add_to_itunes(self.dir, FakeItunes(), cancel=cancel)
        self.assertTrue(r.cancelled)
        self.assertEqual(r.done, 0)

    def test_empty_folder_does_not_start_itunes(self):
        with tempfile.TemporaryDirectory() as d:
            r = itunes_service.add_to_itunes(Path(d), runner=None)
        self.assertEqual(r.total, 0)

    def test_script_never_assigns_lyrics(self):
        # 가사를 대입하면 아이튠즈가 파일을 다시 쓴다 → 읽기만 해야 한다
        s = itunes_com.SCRIPT
        self.assertIn("$t.Lyrics", s)
        self.assertNotRegex(s, r"\.Lyrics\s*=")
        self.assertNotIn("UpdateIPod", s)
        self.assertNotIn("Sync", s)
        enc = itunes_com._encoded("한글 'x'")
        self.assertEqual(base64.b64decode(enc).decode("utf-16-le"), "한글 'x'")


if __name__ == "__main__":
    unittest.main()
