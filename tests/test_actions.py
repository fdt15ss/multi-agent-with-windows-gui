import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from magent import actions
from magent.actions import ActionError, apply, undo, validate


def act(op, src="", dst="", content=""):
    return {"op": op, "src": src, "dst": dst, "content": content}


def snapshot(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
            for p in root.rglob("*")}


def link_dir(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class ActionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root, self.outside, self.trash = base / "작업 폴더", base / "밖", base / "trash"
        self.root.mkdir()
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("비밀", encoding="utf-8")
        for name in ("a.pdf", "b.txt", "공백 있는 파일.txt"):
            (self.root / name).write_text(name, encoding="utf-8")
        self.log = []

    def record(self, seq, **fields):
        self.log.append((seq, fields))

    def apply(self, *raw):
        self.rows = validate(self.root, list(raw))
        apply(self.root, self.rows, self.record)

    def undo(self):
        return undo(self.root, self.rows, self.trash, self.record)

    def rejects(self, *cases):
        before = snapshot(self.root)
        for raw in cases:
            with self.subTest(raw), self.assertRaises(ActionError):
                validate(self.root, raw if isinstance(raw, list) else [raw])
        self.assertEqual(snapshot(self.root), before)

    def test_rejects_escape(self):
        for bad in ("../x", "..\\x", "a/../../x", "/etc/x", "C:\\x", "C:x", "\\\\server\\x", "", ".", "x//y"):
            self.rejects(act("move", "a.pdf", bad), act("write", dst=bad), act("copy", bad, "new.txt"))

    def test_rejects_links(self):
        link_dir(self.root / "link", self.outside)
        self.rejects(act("move", "a.pdf", "link/a.pdf"), act("copy", "link/secret.txt", "s.txt"),
                     act("move", "link", "other"), act("mkdir", dst="link/new"))

    def test_rejects_windows_special_names(self):
        for bad in ("CON", "nul.txt", "문서/com1", "a.txt:stream", "a.", "a ", "a?.txt", "a\n.txt"):
            self.rejects(act("move", "a.pdf", bad))

    def test_rejects_existing_and_duplicate_targets(self):
        self.rejects(act("move", "a.pdf", "b.txt"), act("write", dst="B.TXT"), act("mkdir", dst="b.txt"),
                     [act("move", "a.pdf", "x"), act("move", "b.txt", "x")],
                     [act("write", dst="New.txt"), act("write", dst="new.TXT")])

    def test_understands_earlier_actions(self):
        rows = validate(self.root, [act("mkdir", dst="문서/"), act("move", "./a.pdf", "문서\\a.pdf")])
        self.assertEqual([(r.seq, r.op, r.src, r.dst) for r in rows],
                         [(0, "mkdir", "", "문서"), (1, "move", "a.pdf", "문서/a.pdf")])
        self.rejects(act("move", "a.pdf", "문서/a.pdf"),
                     [act("move", "a.pdf", "x"), act("copy", "a.pdf", "y")], act("copy", "none", "y"))

    def test_existing_folder_is_reused(self):
        (self.root / "문서").mkdir()
        rows = validate(self.root, [act("mkdir", dst="문서"), act("move", "a.pdf", "문서/a.pdf")])
        self.assertEqual([r.op for r in rows], ["move"])

    def test_move_accepts_only_regular_files(self):
        (self.root / "폴더").mkdir()
        self.rejects(act("move", "폴더", "새폴더"))

    def test_one_bad_action_rejects_everything(self):
        self.rejects([act("mkdir", dst="문서"), act("move", "a.pdf", "../a.pdf")])

    def test_apply_revalidates(self):
        rows = validate(self.root, [act("write", dst="first.txt"), act("move", "a.pdf", "new.pdf")])
        (self.root / "new.pdf").write_text("기존", encoding="utf-8")
        with self.assertRaises(ActionError):
            apply(self.root, rows, self.record)
        self.assertEqual((self.root / "new.pdf").read_text(encoding="utf-8"), "기존")
        self.assertFalse((self.root / "first.txt").exists())
        self.assertEqual(self.log, [])

    def test_apply_stops_at_first_failure(self):
        rows = validate(self.root, [act("write", dst="1"), act("move", "a.pdf", "2"), act("write", dst="3")])
        with mock.patch.object(actions.os, "rename", side_effect=OSError("잠김")), self.assertRaises(OSError):
            apply(self.root, rows, self.record)
        self.assertEqual([r.status for r in rows], ["done", "applying", "planned"])
        self.assertFalse((self.root / "3").exists())

    def test_undo_restores_tree(self):
        before = snapshot(self.root)
        self.apply(act("mkdir", dst="문서"), act("move", "a.pdf", "문서/a.pdf"),
                   act("move", "공백 있는 파일.txt", "문서/공백 있는 파일.txt"),
                   act("copy", "b.txt", "문서/b.txt"), act("write", dst="문서/목록.md", content="목록"))
        self.assertNotEqual(snapshot(self.root), before)
        self.assertEqual(self.undo(), [])
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(len(list(self.trash.iterdir())), 2)
        self.assertEqual({r.status for r in self.rows}, {"undone"})

    def test_undo_after_partial_failure(self):
        before = snapshot(self.root)
        self.rows = validate(self.root, [act("mkdir", dst="d"), act("move", "a.pdf", "d/a"), act("move", "b.txt", "d/b")])
        real, calls = os.rename, []

        def second_fails(*a):
            calls.append(a)
            if len(calls) == 2:
                raise OSError("잠김")
            real(*a)
        with mock.patch.object(actions.os, "rename", second_fails), self.assertRaises(OSError):
            apply(self.root, self.rows, self.record)
        self.assertEqual(self.undo(), [])
        self.assertEqual(snapshot(self.root), before)

    def test_failed_copy_or_write_leaves_no_partial_file(self):
        def disk_full(source, out):
            out.write(source.read(2))
            raise OSError(28, "공간 부족")
        before = snapshot(self.root)
        for raw in (act("copy", "a.pdf", "new"), act("write", dst="new", content="내용")):
            with self.subTest(raw["op"]):
                self.rows = validate(self.root, [raw])
                with mock.patch.object(actions.shutil, "copyfileobj", disk_full), self.assertRaises(OSError):
                    apply(self.root, self.rows, self.record)
                self.assertEqual(snapshot(self.root), before)
                self.assertEqual(self.undo(), [])

    def test_file_made_by_someone_else_is_not_removed(self):
        self.rows = validate(self.root, [act("write", dst="new", content="내용")])

        def record(seq, **fields):  # 검사한 뒤 쓰기 직전에 다른 프로그램이 같은 이름을 만든다
            (self.root / "new").write_text("남의 파일", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            apply(self.root, self.rows, record)
        self.assertEqual(len(self.undo()), 1)
        self.assertEqual((self.root / "new").read_text(encoding="utf-8"), "남의 파일")

    def test_undo_moves_partial_file_left_by_a_crash(self):
        for raw in (act("copy", "a.pdf", "new"), act("write", dst="new", content="a.pdf 목록")):
            with self.subTest(raw["op"]):
                self.apply(raw)
                (self.root / "new").write_bytes(b"a.p")
                self.assertEqual(len(self.undo()), 1)  # 끝난 작업이면 사용자가 고친 파일이다
                self.rows[0].status = "applying"
                self.assertEqual(self.undo(), [])
                self.assertFalse((self.root / "new").exists())
                self.assertEqual((self.trash / "000-new").read_bytes(), b"a.p")
                (self.trash / "000-new").unlink()

    def test_undo_keeps_changed_file(self):
        self.apply(act("move", "a.pdf", "x.pdf"))
        (self.root / "x.pdf").write_text("수정함", encoding="utf-8")
        self.assertEqual(len(self.undo()), 1)
        self.assertEqual((self.root / "x.pdf").read_text(encoding="utf-8"), "수정함")
        self.assertFalse((self.root / "a.pdf").exists())

    def test_undo_does_not_overwrite_original_path(self):
        self.apply(act("move", "a.pdf", "x.pdf"))
        (self.root / "a.pdf").write_text("새 파일", encoding="utf-8")
        self.assertEqual(len(self.undo()), 1)
        self.assertEqual((self.root / "a.pdf").read_text(encoding="utf-8"), "새 파일")
        self.assertTrue((self.root / "x.pdf").exists())

    def test_undo_keeps_nonempty_folder(self):
        self.apply(act("mkdir", dst="d"))
        (self.root / "d" / "mine").write_text("x", encoding="utf-8")
        self.assertEqual(len(self.undo()), 1)
        self.assertTrue((self.root / "d" / "mine").exists())

    def test_undo_refuses_folder_replaced_by_link(self):
        self.apply(act("mkdir", dst="d"), act("copy", "a.pdf", "d/secret.txt"))
        (self.root / "d" / "secret.txt").unlink()
        (self.root / "d").rmdir()
        (self.outside / "secret.txt").write_text("a.pdf", encoding="utf-8")
        link_dir(self.root / "d", self.outside)
        self.assertTrue(self.undo())
        self.assertTrue((self.outside / "secret.txt").exists())
