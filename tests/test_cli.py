import msvcrt
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from magent.cli import ConsoleUI, main
from magent.health import Check
from magent.orchestrator import Orchestrator, Paused
from magent.store import ActionRow, Options, Store
from tests.fakes import FakeAgent, FakeUI
from tests.test_orchestrator import PASS, PUBLIC, fail, plan

REPO = Path(__file__).resolve().parent.parent


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.data = self.dir / "data"
        self.checks = lambda config, client, need_hermes: [Check("x", True, "정상")]

    def run_main(self, *argv, hermes=(), openclaw=(), answers=()):
        self.hermes, self.openclaw = FakeAgent("hermes", hermes), FakeAgent("openclaw", openclaw)
        self.ui = FakeUI(answers)
        return main(list(argv), data_dir=self.data, results_dir=self.dir / "results", hermes=self.hermes,
                    openclaw=self.openclaw, ui=self.ui, ready=lambda *a: self.checks(*a))

    def output(self):
        return "\n".join(self.ui.messages)

    def seed(self, status, rows=()):
        store = Store(self.data / "magent.db")
        rid = store.create("의뢰", Options(dir=str(self.dir)))
        store.update(rid, status=status)
        store.save_actions(rid, list(rows))
        store.close()
        return rid

    def result(self):
        return next((self.dir / "results").rglob("result.md")).read_text(encoding="utf-8")

    def test_request_writes_result(self):
        self.assertEqual(self.run_main("알려줘", hermes=["답변 본문"], openclaw=[PUBLIC, plan("text"), PASS]), 0)
        self.assertIn("답변 본문", self.result())
        self.assertIn("result.md", self.output())

    def test_failed_request_returns_1(self):
        self.assertEqual(self.run_main("a", hermes=["x", "x"], openclaw=[PUBLIC, plan("text"), fail(), fail()]), 1)
        self.assertTrue(self.result().startswith("# 실패"))
        self.assertNotIn("완료", self.output())

    def test_bad_inputs_stop_before_any_call(self):
        cp949 = self.dir / "c.txt"
        cp949.write_bytes("한글".encode("cp949"))
        self.assertEqual(self.run_main("정리해줘", "--file", str(cp949)), 2)
        self.assertIn("UTF-8", self.output())
        self.assertEqual(self.run_main("정리해줘", "--dir", str(self.dir / "none")), 2)
        self.assertEqual(self.run_main("가" * 8001), 2)
        self.assertEqual(self.run_main("  "), 2)

    def test_usage_errors(self):
        for argv in ([], ["show"], ["undo"], ["a", "b"], ["a", "--unknown"], ["show", "이상한값"]):
            with self.subTest(argv), mock.patch("sys.stderr"):
                self.assertEqual(self.run_main(*argv), 2)

    def test_request_named_like_command(self):
        self.assertEqual(self.run_main("list"), 0)
        self.assertEqual(self.run_main("list 명령을 설명해줘", hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS]), 0)
        self.assertEqual(len(self.hermes.prompts), 1)

    def test_paths_are_stored_absolute(self):
        (self.dir / "m.md").write_text("메모", encoding="utf-8")
        old = os.getcwd()
        os.chdir(self.dir)
        try:
            self.run_main("정리", "--file", "m.md", openclaw=[plan("text"), "답", PASS])
        finally:
            os.chdir(old)
        store = Store(self.data / "magent.db")
        self.assertTrue(Path(store.list()[0].options.files[0]).is_absolute())
        store.close()

    def test_unknown_id_returns_1(self):
        for command in ("show", "resume", "undo"):
            self.assertEqual(self.run_main(command, "20200101-0001"), 1)

    def test_show_reports_calls(self):
        self.run_main("a", "--private", openclaw=[plan("text"), "답", PASS])
        self.assertEqual(self.run_main("list"), 0)
        rid = self.output().split()[0]
        self.assertEqual(self.run_main("show", rid), 0)
        self.assertIn("Hermes 호출 0건", self.output())
        self.assertIn("OpenClaw 호출 4건", self.output())

    def test_interrupt_then_resume(self):
        code = self.run_main("a", hermes=[KeyboardInterrupt()], openclaw=[PUBLIC, plan("text")])
        self.assertEqual(code, 130)
        self.assertIn("magent resume", self.output())
        self.run_main("list")
        rid = self.output().split()[0]
        self.assertEqual(self.run_main("resume", rid, hermes=["답"], openclaw=[PASS]), 0)

    def interrupt_question(self, *argv, openclaw):
        """터미널 질문에서 Ctrl+C를 누르고, 남은 의뢰를 반환한다."""
        ui, self.openclaw = ConsoleUI(), FakeAgent("openclaw", openclaw)
        with mock.patch("builtins.input", side_effect=KeyboardInterrupt), mock.patch("builtins.print"):
            code = main(list(argv), data_dir=self.data, results_dir=self.dir / "results", ui=ui,
                        hermes=FakeAgent("hermes"), openclaw=self.openclaw, ready=lambda *a: self.checks(*a))
        self.assertEqual((code, self.openclaw.replies), (130, []))
        store = Store(self.data / "magent.db")
        request, = store.list()
        store.close()
        self.assertEqual(request.status, "running")
        return request

    def test_interrupt_at_visibility_question_stops(self):
        request = self.interrupt_question("a", openclaw=['{"visibility":"unsure"}'])
        self.assertIsNone(request.visibility)
        self.assertEqual(self.run_main("resume", request.id, answers=[True], hermes=["답"],
                                       openclaw=[plan("text"), PASS]), 0)

    def test_interrupt_at_approval_can_be_resumed(self):
        folder = self.dir / "f"
        folder.mkdir()
        (folder / "a.txt").write_text("a", encoding="utf-8")
        actions = '{"actions":[{"op":"move","src":"a.txt","dst":"b.txt"}]}'
        request = self.interrupt_question("정리", "--dir", str(folder),
                                          openclaw=[plan("files", kind="files"), actions, PASS])
        self.assertTrue((folder / "a.txt").exists())
        self.assertEqual(self.run_main("resume", request.id, answers=[True]), 0)
        self.assertTrue((folder / "b.txt").exists())

    def test_outage_suggests_resume(self):
        with mock.patch.object(Orchestrator, "execute", side_effect=Paused("응답 없음.")):
            self.assertEqual(self.run_main("a"), 1)
        self.assertIn("응답 없음", self.output())
        self.assertIn("magent resume", self.output())

    def test_resume_only_running(self):
        self.assertEqual(self.run_main("resume", self.seed("done")), 1)
        rid = self.seed("applying", [ActionRow(0, "move", "a", "b", status="done")])
        self.assertEqual(self.run_main("resume", rid), 1)
        self.assertIn(f"magent undo {rid}", self.output())

    def test_undo_without_actions(self):
        self.assertEqual(self.run_main("undo", self.seed("done")), 1)

    def test_undo_reports_leftovers(self):
        rid = self.seed("done", [ActionRow(0, "move", "a", "missing", status="done", sha256="x")])
        self.assertEqual(self.run_main("undo", rid), 1)
        self.assertIn("missing", self.output())

    def test_not_ready_stops_before_work(self):
        self.checks = lambda *a: [Check("OpenClaw 연결", False, "응답 없음")]
        self.assertEqual(self.run_main("a"), 1)
        self.assertIn("응답 없음", self.output())

    def test_private_request_only_checks_openclaw(self):
        seen = []
        self.checks = lambda c, cl, need_hermes: seen.append(need_hermes) or [Check("x", True, "")]
        self.run_main("a", "--private", openclaw=[plan("text"), "답", PASS])
        self.assertEqual(seen, [False])

    def test_hermes_is_checked_before_first_use(self):
        self.checks = lambda c, cl, need_hermes: [Check("Hermes 도구 제한", not need_hermes, "켜진 도구: terminal, web")]
        self.assertEqual(self.run_main("a", openclaw=[PUBLIC, plan("text")], answers=[False]), 1)
        self.assertEqual(self.hermes.prompts, [])

    def test_second_instance_is_refused(self):
        self.data.mkdir()
        with (self.data / "magent.lock").open("a+b") as f:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            self.assertEqual(self.run_main("a"), 1)
            self.assertEqual(self.run_main("list"), 0)
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

    def test_console_confirm_defaults_to_no(self):
        for typed in ("", "n", "yes please", EOFError()):
            with self.subTest(typed), mock.patch("builtins.input", side_effect=[typed]), mock.patch("builtins.print"):
                self.assertFalse(ConsoleUI().confirm("?"))
        for typed in ("y", "Y", " yes "):
            with mock.patch("builtins.input", side_effect=[typed]):
                self.assertTrue(ConsoleUI().confirm("?"))

    def test_korean_output_when_redirected(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env |= {"USERPROFILE": str(self.dir), "PYTHONPATH": str(REPO)}
        done = subprocess.run([sys.executable, "-m", "magent", "list"], capture_output=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("의뢰가 없습니다", done.stdout.decode("utf-8"))

    def test_internal_key_error_is_not_reported_as_unknown_id(self):
        with mock.patch("magent.orchestrator.Orchestrator.execute", side_effect=KeyError("bug")), self.assertRaises(KeyError):
            self.run_main("a")

    def test_empty_dir_is_rejected(self):
        self.assertEqual(self.run_main("a", "--dir", ""), 2)

    def test_answer_survives_unwritable_results(self):
        (self.dir / "results").write_text("파일", encoding="utf-8")
        self.assertEqual(self.run_main("a", hermes=["귀한 답"], openclaw=[PUBLIC, plan("text"), PASS]), 0)
        self.assertIn("귀한 답", self.output())
        self.assertIn("저장하지 못했습니다", self.output())
        (self.dir / "results").unlink()
        self.run_main("list")
        self.assertEqual(self.run_main("show", self.output().split()[0]), 0)
        self.assertIn("귀한 답", self.result())

    def test_interrupt_during_file_work_suggests_undo(self):
        from tests.test_actions import act
        from tests.test_files_flow import FILES, propose
        root = self.dir / "root"
        root.mkdir()
        (root / "a.pdf").write_text("a", encoding="utf-8")
        with mock.patch("magent.actions.os.rename", side_effect=KeyboardInterrupt):
            code = self.run_main("정리", "--dir", str(root), answers=[True],
                                 openclaw=[FILES, propose(act("move", "a.pdf", "b.pdf")), PASS])
        self.assertEqual(code, 130)
        self.assertIn("magent undo", self.output())
        self.assertNotIn("magent resume", self.output())

    def test_undo_rewrites_result(self):
        from tests.test_actions import act
        from tests.test_files_flow import FILES, propose
        root = self.dir / "root"
        root.mkdir()
        (root / "a.pdf").write_text("a", encoding="utf-8")
        self.run_main("정리", "--dir", str(root), answers=[True],
                      openclaw=[FILES, propose(act("move", "a.pdf", "b.pdf")), PASS])
        self.run_main("list")
        self.assertEqual(self.run_main("undo", self.output().split()[0]), 0)
        self.assertTrue(self.result().startswith("# 취소"))

    def test_console_output_hides_control_characters(self):
        with mock.patch("builtins.print") as printed:
            ConsoleUI().say("줄1\n\x1b[2J줄2")
        self.assertEqual(printed.call_args.args[0], "줄1\n\\x1b[2J줄2")
