import json
import unittest
from unittest import mock

from magent.cli import ConsoleUI
from magent.orchestrator import Paused
from magent.prompts import FormatError, parse_questions
from magent.report import render_result
from magent.store import Options
from tests.fakes import FakeUI
from tests.test_orchestrator import DOWN, PASS, PUBLIC, FlowCase, plan


def questions(*texts):
    return json.dumps({"questions": list(texts)}, ensure_ascii=False)


class ClarifyTest(FlowCase):
    def go(self, clarify, replies=(), text="밥 차려줘", options=Options(), **kw):
        self.make(**kw)
        self.openclaw.clarify = list(clarify)
        self.ui.replies = list(replies)
        self.rid = self.orch.submit(text, options)
        return self.orch.execute(self.rid)

    def test_answers_reach_every_later_prompt(self):
        status = self.go([questions("재료는?", "몇 명?")], [["김치", "두 명"]],
                         hermes=["김치찌개"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertEqual(status, "done")
        self.assertEqual(self.ui.asked, [["재료는?", "몇 명?"]])
        for prompt in self.openclaw.prompts + self.hermes.prompts:  # 공개 판단, 계획, 검수, 작업
            for word in ("밥 차려줘", "재료는?", "김치", "두 명"):
                self.assertIn(word, prompt)
        self.assertIn("김치", render_result(self.store.get(self.rid), self.store.steps(self.rid)))

    def test_private_answer_never_reaches_hermes(self):
        self.go([questions("누구?")], [["김민수 010-1234-5678"]],
                openclaw=['{"visibility":"private"}', plan("text"), "결과", PASS])
        self.assertIn("김민수", self.openclaw.prompts[0])
        self.assertEqual(self.hermes.prompts, [])

    def test_no_question_goes_straight_on(self):
        self.go([], hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertEqual(self.ui.asked, [])
        self.assertEqual(self.store.get(self.rid).answers, [])

    def test_blank_answer_means_decide_yourself(self):
        self.go([questions("재료는?", "몇 명?")], [["", "두 명"]], hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertIn("답하지 않음", self.hermes.prompts[0])

    def test_attachments_are_seen_before_asking(self):
        memo = self.dir / "m.md"
        memo.write_text("두부 한 모", encoding="utf-8")
        self.go([], options=Options(files=(str(memo),)), openclaw=[plan("text"), "답", PASS])
        self.assertIn("두부 한 모", self.openclaw.clarify_prompts[0])
        self.assertEqual(self.hermes.prompts, [])

    def test_folder_request_is_never_questioned(self):
        folder = self.dir / "f"
        folder.mkdir()
        self.go([questions("경로는?")], options=Options(dir=str(folder)), openclaw=[plan("text"), "답", PASS])
        self.assertEqual((self.openclaw.clarify_prompts, self.ui.asked), ([], []))

    def test_unreadable_judgement_does_not_block(self):
        self.assertEqual(self.go(["엉망", "엉망"], hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS]), "done")

    def test_openclaw_outage_pauses(self):
        with self.assertRaises(Paused):
            self.go([DOWN, DOWN])

    def test_interrupted_question_is_asked_again_without_new_judgement(self):
        with self.assertRaises(KeyboardInterrupt):
            self.go([questions("재료는?")], [KeyboardInterrupt()], hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS])
        self.orch.ui = self.ui = FakeUI()
        self.ui.replies = [["김치"]]
        self.assertEqual(self.orch.execute(self.rid), "done")
        self.assertEqual(self.ui.asked, [["재료는?"]])
        self.assertEqual(len(self.openclaw.clarify_prompts), 1)

    def test_parse_limits(self):
        self.assertEqual(parse_questions(questions(" 하나? ")), ["하나?"])
        for bad in (questions("a", "b", "c", "d"), questions(" "), questions("재료는有什么?"), "{}", '{"questions":"a"}'):
            with self.subTest(bad), self.assertRaises(FormatError):
                parse_questions(bad)

    def test_console(self):
        with mock.patch("builtins.print"):
            with mock.patch("builtins.input", side_effect=["김치", ""]):
                self.assertEqual(ConsoleUI().ask(["재료는?", "몇 명?"]), ["김치", ""])
            with mock.patch("builtins.input", side_effect=EOFError):
                self.assertEqual(ConsoleUI().ask(["재료는?", "몇 명?"]), ["", ""])
            with mock.patch("builtins.input", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                ConsoleUI().ask(["재료는?"])


if __name__ == "__main__":
    unittest.main()
