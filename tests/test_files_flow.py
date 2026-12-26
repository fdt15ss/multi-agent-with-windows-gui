import json
from unittest import mock

from magent import actions
from magent.inputs import InputError, list_entries
from magent.store import Options
from tests.test_actions import act, snapshot
from tests.test_orchestrator import PASS, FlowCase, fail, plan

FILES = plan("files", kind="files")


def propose(*items):
    return json.dumps({"actions": list(items)}, ensure_ascii=False)


class FilesFlowTest(FlowCase):
    def setUp(self):
        super().setUp()
        self.root = self.dir / "root"
        self.root.mkdir()

    def files(self, *names):
        for n in names:
            (self.root / n).write_text("내용비밀 " + n, encoding="utf-8")
        self.before = snapshot(self.root)

    def go(self, *replies, answers=()):
        return self.run_flow("종류별로 정리", Options(dir=str(self.root)), openclaw=[FILES, *replies],
                             answers=answers, trash_dir=self.dir / "trash")

    def test_list_entries(self):
        self.files("b.txt", "a.txt", ".hidden")
        (self.root / "sub").mkdir()
        self.assertEqual([e["name"] for e in list_entries(self.root)], ["a.txt", "b.txt"])
        self.assertEqual(set(list_entries(self.root)[0]), {"name", "size", "modified"})
        self.files(*[f"f{i}" for i in range(199)])
        with self.assertRaisesRegex(InputError, "200"):
            list_entries(self.root)

    def test_approval_then_undo(self):
        self.files("a.pdf", "b.jpg")
        status = self.go(propose(act("mkdir", dst="문서"), act("move", "a.pdf", "문서/a.pdf")), PASS, answers=[True])
        self.assertEqual(status, "done")
        self.assertTrue((self.root / "문서" / "a.pdf").exists())
        self.assertEqual(self.orch.undo(self.rid), [])
        self.assertEqual(snapshot(self.root), self.before)

    def test_approval_shows_every_action(self):
        self.files("a.pdf", "b.jpg")
        self.go(propose(act("move", "a.pdf", "새이름.pdf"), act("copy", "b.jpg", "사본.jpg")), PASS, answers=[False])
        shown = "\n".join(self.ui.messages)
        for name in ("a.pdf", "새이름.pdf", "b.jpg", "사본.jpg"):
            self.assertIn(name, shown)
        self.assertIn("2개", self.ui.questions[0])

    def test_declining_changes_nothing(self):
        self.files("a.pdf")
        self.assertEqual(self.go(propose(act("move", "a.pdf", "b.pdf")), PASS, answers=[False]), "cancelled")
        self.assertEqual(snapshot(self.root), self.before)

    def test_81_files_use_three_batches(self):
        self.files(*[f"f{i:02}.txt" for i in range(81)])
        batches = [propose(act("mkdir", dst="문서"), act("move", "f00.txt", "문서/f00.txt")), PASS,
                   propose(act("mkdir", dst="문서"), act("move", "f40.txt", "문서/f40.txt")), PASS, propose(), PASS]
        self.assertEqual(self.go(*batches, answers=[True]), "done")
        prompts = [p for p in self.openclaw.prompts if "작업 목록을 제안한다" in p]
        self.assertEqual(len(prompts), 3)
        self.assertIn("문서", prompts[1].split("[파일]")[0].split("[이미 있거나")[1])
        self.assertNotIn("내용비밀", "".join(self.openclaw.prompts))
        self.assertEqual(len(list((self.root / "문서").iterdir())), 2)

    def test_invalid_proposal_is_reworked_once(self):
        self.files("a.pdf")
        bad = propose(act("move", "a.pdf", "../x"))
        self.assertEqual(self.go(bad, PASS, bad, PASS), "failed")
        self.assertEqual((self.ui.questions, snapshot(self.root)), ([], self.before))

    def test_rejected_review_is_reworked_once(self):
        self.files("a.pdf")
        good = propose(act("move", "a.pdf", "b.pdf"))
        self.assertEqual(self.go(good, fail("이름을 바꾸지 마세요"), good, PASS, answers=[True]), "done")
        self.assertIn("이름을 바꾸지 마세요", self.openclaw.prompts[3])

    def test_only_listed_files_can_be_touched(self):
        self.files("a.pdf", ".env")
        bad = propose(act("move", ".env", "env.txt"))
        self.assertEqual(self.go(bad, PASS, bad, PASS), "failed")

    def test_no_actions_needed_is_done(self):
        self.files("a.pdf")
        self.assertEqual(self.go(propose(), PASS), "done")
        self.assertIn("바꿀 파일이 없습니다", self.store.steps(self.rid)[0].result)

    def test_empty_folder_is_done_without_asking_model(self):
        self.assertEqual(self.go(), "done")

    def test_apply_failure_reports_partial_work(self):
        self.files("a.pdf", "b.jpg")
        real, calls = actions.os.rename, []

        def second_fails(*a):
            calls.append(a)
            if len(calls) == 2:
                raise OSError("잠김")
            real(*a)
        with mock.patch.object(actions.os, "rename", second_fails):
            status = self.go(propose(act("move", "a.pdf", "1"), act("move", "b.jpg", "2")), PASS, answers=[True])
        self.assertEqual(status, "failed")
        self.assertIn("2개 중 1개", self.error())
        self.assertIn(f"magent undo {self.rid}", self.error())
        self.assertEqual(self.orch.undo(self.rid), [])
        self.assertEqual(snapshot(self.root), self.before)

    def test_interrupted_apply_is_not_resumed(self):
        self.files("a.pdf")
        with mock.patch.object(actions.os, "rename", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.go(propose(act("move", "a.pdf", "1")), PASS, answers=[True])
        self.assertEqual(self.store.get(self.rid).status, "applying")
        self.assertEqual(self.orch.execute(self.rid), "applying")
        self.assertEqual(snapshot(self.root), self.before)
        self.assertEqual(self.orch.undo(self.rid), [])

    def test_control_characters_are_escaped_on_screen(self):
        self.files("a.pdf")
        self.go(propose(act("write", dst="메모.md", content="줄1\n\x1b[2J줄2")), PASS, answers=[False])
        self.assertNotIn("\x1b", "\n".join(self.ui.messages))

    def test_attachment_guides_the_proposal(self):
        self.files("a.pdf")
        rules = self.dir / "rules.md"
        rules.write_text("규칙: PDF는 서류함으로", encoding="utf-8")
        self.run_flow("규칙대로 정리", Options(files=(str(rules),), dir=str(self.root)),
                      openclaw=[FILES, propose(), PASS])
        self.assertIn("서류함으로", self.openclaw.prompts[1])
        self.assertIn("서류함으로", self.openclaw.prompts[2])

    def test_text_after_files_is_kept(self):
        self.files("a.pdf")
        status = self.run_flow("정리하고 안내문 써줘", Options(dir=str(self.root)), answers=[True], openclaw=[
            plan("files", "text", kind="files"), propose(act("move", "a.pdf", "b.pdf")), PASS, "안내문", PASS])
        self.assertEqual(status, "done")
        self.assertEqual([s.mode for s in self.store.steps(self.rid)], ["files", "text"])

    def test_unused_folder_is_reported(self):
        self.run_flow("설명해줘", Options(dir=str(self.root)), openclaw=[plan("text"), "답", PASS])
        self.assertIn("파일 작업", self.store.steps(self.rid)[0].data["notice"])

    def test_decomposed_korean_names_are_matched(self):
        import unicodedata
        name = unicodedata.normalize("NFD", "보고서.pdf")
        self.files(name)
        self.assertEqual(self.go(propose(act("move", "보고서.pdf", "새이름.pdf")), PASS, answers=[True]), "done")

    def test_undo_marks_request(self):
        self.files("a.pdf")
        self.go(propose(act("move", "a.pdf", "b.pdf")), PASS, answers=[True])
        self.orch.undo(self.rid)
        request = self.store.get(self.rid)
        self.assertEqual(request.status, "cancelled")
        self.assertIn("되돌렸습니다", request.error)

    def test_undo_closes_request_stopped_before_first_action(self):
        self.files("a.pdf")
        with mock.patch.object(actions, "_expected_hash", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.go(propose(act("move", "a.pdf", "1")), PASS, answers=[True])
        self.assertEqual(self.orch.undo(self.rid), [])
        self.assertEqual(self.store.get(self.rid).status, "cancelled")

    def test_long_new_file_says_it_is_shortened(self):
        self.files("a.pdf")
        self.go(propose(act("write", dst="메모.md", content="가" * 5000)), PASS, answers=[False])
        self.assertIn("앞 2,000자만 표시", "\n".join(self.ui.messages))

    def test_proposal_is_reviewed_as_a_plan(self):
        """글쓰기용 검수 규칙을 쓰면 모델이 move를 실행했다는 말로 오해해 멀쩡한 제안을 떨어뜨린다."""
        self.files("a.pdf")
        self.go(propose(act("move", "a.pdf", "b.pdf")), PASS, answers=[True])
        review = self.openclaw.prompts[2]
        self.assertIn("아직 하나도 실행하지 않았다", review)
        self.assertNotIn("실행하지 않은 일을 했다고", review)
