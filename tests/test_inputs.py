import tempfile
import unittest
from pathlib import Path

from magent.inputs import InputError, read_attachment, split_text


class InputsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def file(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_reads_utf8_and_strips_bom(self):
        self.assertEqual(read_attachment(self.file("a.txt", "가".encode("utf-8-sig"))), "가")
        self.assertEqual(read_attachment(self.file("a.MD", "나".encode())), "나")

    def test_rejects_unusable_files(self):
        cp949 = self.file("c.txt", "한글".encode("cp949"))
        with self.assertRaisesRegex(InputError, "UTF-8"):
            read_attachment(cp949)
        for path in (self.file("a.pdf", b"x"), self.dir, self.dir / "none.txt", self.file("e.txt", b" ")):
            with self.subTest(path.name), self.assertRaises(InputError):
                read_attachment(path)

    def test_split_keeps_every_character(self):
        for text in ("짧음", "가" * 30000, ("줄 하나\n" * 5000)):
            parts = split_text(text)
            self.assertEqual("".join(parts), text)
            self.assertTrue(all(len(p) <= 12000 for p in parts))
