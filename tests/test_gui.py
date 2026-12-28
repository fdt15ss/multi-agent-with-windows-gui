import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication

from magent.cli import main as cli_main
from magent.gui import ApprovalDialog, QuestionDialog, Window
from magent.health import Check
from magent.orchestrator import Orchestrator, Paused
from magent import session
from magent.store import ActionRow, Options, Store
from tests.fakes import FakeAgent, FakeUI
from tests.test_actions import act, snapshot
from tests.test_files_flow import FILES, propose
from tests.test_orchestrator import PASS, PUBLIC, plan

app = QApplication.instance() or QApplication([])


class GuiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.data = self.dir / "data"
        self.root = self.dir / "root"
        self.root.mkdir()
        self.checks = [Check("x", True, "정상")]

    def open(self, hermes=(), openclaw=(), answers=()):
        self.hermes, self.openclaw = FakeAgent("hermes", hermes), FakeAgent("openclaw", openclaw)
        self.window = Window(data_dir=self.data, results_dir=self.dir / "results", hermes=self.hermes,
                             openclaw=self.openclaw, ready=lambda *a: self.checks, check_servers=False)
        self.addCleanup(self.window.shutdown)
        self.asked = []
        replies = list(answers)
        self.window.ask_user = lambda question, lines: self.asked.append((question, lines)) or replies.pop(0)
        return self.window

    def wait(self, done=None):
        done = done or (lambda: not self.window.worker.busy)
        end = time.monotonic() + 15
        while not done():
            self.assertLess(time.monotonic(), end, "시간 초과")
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

    def send(self, text, **kw):
        self.open(**kw)
        self.window.input.setPlainText(text)
        self.window.send()
        self.wait()

    def requests(self):
        store = Store(self.data / "magent.db")
        try:
            return store.list()
        finally:
            store.close()

    def test_request_shows_result(self):
        self.send("알려줘", hermes=["| 가 | 나 |\n|---|---|\n| 답변 | 본문 |"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertIn("답변", self.window.result.toPlainText())
        self.assertNotIn("|---|", self.window.result.toPlainText())
        self.assertIn("완료", self.window.meta.text())
        self.assertEqual(self.window.input.toPlainText(), "")
        self.assertTrue(next((self.dir / "results").rglob("result.md")).exists())
        self.assertEqual(self.window.history.count(), 1)

    def test_terminal_requests_are_listed(self):
        cli_main(["터미널 의뢰", "--private"], data_dir=self.data, results_dir=self.dir / "results", ui=FakeUI(),
                 hermes=FakeAgent("hermes"), openclaw=FakeAgent("openclaw", [plan("text"), "답", PASS]),
                 ready=lambda *a: self.checks)
        self.open()
        self.assertIn("터미널 의뢰", self.window.history.item(0).text())
        self.window.history.setCurrentRow(0)
        self.assertIn("답", self.window.result.toPlainText())

    def test_rejected_input_keeps_text_and_starts_nothing(self):
        self.open()
        self.window.input.setPlainText("가" * 8001)
        self.window.send()
        self.assertFalse(self.window.worker.busy)
        self.assertIn("8,000자", self.window.notice.text())
        self.assertEqual(len(self.window.input.toPlainText()), 8001)

    def test_not_ready_keeps_text(self):
        self.checks = [Check("OpenClaw 연결", False, "응답 없음")]
        self.send("의뢰")
        self.assertIn("응답 없음", self.window.notice.text())
        self.assertEqual(self.window.input.toPlainText(), "의뢰")
        self.assertEqual(self.requests(), [])

    def test_input_written_while_checking_servers_is_kept(self):
        self.open(hermes=["답"], openclaw=[plan("text"), "답", PASS])
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.window.worker.ready = lambda *a: gate.wait(10) and self.checks
        old, new = self.dir / "old.md", self.dir / "new.md"
        for path in (old, new):
            path.write_text("메모", encoding="utf-8")
        self.window.add_paths([str(old), str(self.root)])
        self.window.input.setPlainText("첫 의뢰")
        self.window.send()
        self.window.input.setPlainText("다음 의뢰")
        self.window.private.click()
        self.window.add_paths([str(new)])
        gate.set()
        self.wait()
        self.assertEqual([r.text for r in self.requests()], ["첫 의뢰"])
        self.assertEqual(self.window.input.toPlainText(), "다음 의뢰")
        self.assertEqual((self.window.files, self.window.folder), ([str(new)], None))

    def test_private_choice_for_next_request_is_kept(self):
        for typed in ("의뢰", "다음 의뢰"):
            with self.subTest(typed):
                self.open(hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS])
                gate = threading.Event()
                self.addCleanup(gate.set)
                self.window.worker.ready = lambda *a: gate.wait(10) and self.checks
                self.window.input.setPlainText("의뢰")
                self.window.send()
                self.window.input.setPlainText(typed)
                self.window.private.click()
                gate.set()
                self.wait()
                self.assertTrue(self.window.private.isChecked())

    def test_attachments_force_private(self):
        self.open()
        memo = self.dir / "m.md"
        memo.write_text("메모", encoding="utf-8")
        box = self.window.private
        self.window.add_paths([str(memo)])
        self.assertTrue(box.isChecked())
        self.assertFalse(box.isEnabled())
        self.window.remove_path(str(memo))
        self.assertFalse(box.isChecked())
        self.assertTrue(box.isEnabled())
        self.window.add_paths([str(self.root)])
        self.assertTrue(box.isChecked())
        self.assertEqual(self.window.folder, str(self.root))

    def test_unsupported_file_is_explained(self):
        self.open()
        photo = self.dir / "p.jpg"
        photo.write_bytes(b"x")
        self.window.add_paths([str(photo)])
        self.assertEqual(self.window.files, [])
        self.assertIn(".md", self.window.notice.text())

    def test_attached_request_never_calls_hermes(self):
        self.open(openclaw=[plan("text"), "정리", PASS])
        memo = self.dir / "m.md"
        memo.write_text("메모", encoding="utf-8")
        self.window.add_paths([str(memo)])
        self.window.input.setPlainText("정리")
        self.window.send()
        self.wait()
        self.assertEqual(self.requests()[0].status, "done")
        self.assertEqual(self.hermes.prompts, [])
        self.assertEqual(self.window.files, [])

    def organize(self, answer):
        (self.root / "a.pdf").write_text("a", encoding="utf-8")
        self.before = snapshot(self.root)
        self.open(openclaw=[FILES, propose(act("move", "a.pdf", "b.pdf")), PASS], answers=[answer])
        self.window.add_paths([str(self.root)])
        self.window.input.setPlainText("정리")
        self.window.send()
        self.wait()

    def test_approve_then_undo(self):
        self.organize(True)
        self.assertIn("a.pdf", "".join(self.asked[0][1]))
        self.assertTrue((self.root / "b.pdf").exists())
        self.assertFalse(self.window.undo_button.isHidden())
        self.window.undo()
        self.wait()
        self.assertEqual(snapshot(self.root), self.before)
        self.assertTrue(self.window.undo_button.isHidden())
        self.assertIn("되돌렸습니다", self.window.result.toPlainText())

    def test_refused_approval_changes_nothing(self):
        self.organize(False)
        self.assertEqual(snapshot(self.root), self.before)
        self.assertEqual(self.requests()[0].status, "cancelled")

    def test_dialog_only_runs_on_the_run_button(self):
        def result_of(action):
            dialog = ApprovalDialog(None, "1개 작업을 실행할까요?", ["- 이동  a  →  b"])
            QTimer.singleShot(0, lambda: action(dialog))
            return dialog.exec() == ApprovalDialog.DialogCode.Accepted
        from PySide6.QtTest import QTest
        self.assertFalse(result_of(lambda d: d.close()))
        self.assertFalse(result_of(lambda d: QTest.keyClick(d, Qt.Key.Key_Escape)))
        self.assertFalse(result_of(lambda d: QTest.keyClick(d, Qt.Key.Key_Return)))
        self.assertTrue(result_of(lambda d: d.run_button.click()))

    def test_stop_then_resume(self):
        self.open(hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS])
        real = self.openclaw.run

        def run(prompt, web, timeout, on_tool=None):
            if len(self.openclaw.prompts) == 1:
                self.window.worker.stop()
            return real(prompt, web, timeout)
        self.openclaw.run = run
        self.window.input.setPlainText("의뢰")
        self.window.send()
        self.wait()
        self.assertEqual(self.requests()[0].status, "running")
        self.assertEqual(self.hermes.prompts, [])
        self.assertFalse(self.window.resume_button.isHidden())
        self.openclaw.run = real
        self.window.resume()
        self.wait()
        self.assertEqual(self.requests()[0].status, "done")

    def test_outage_offers_resume(self):
        self.open()
        self.window.input.setPlainText("의뢰")
        with mock.patch.object(Orchestrator, "execute", side_effect=Paused("응답 없음.")):
            self.window.send()
            self.wait()
        self.assertIn("응답 없음", self.window.notice.text())
        self.assertFalse(self.window.resume_button.isHidden())

    def test_stop_while_question_waits_is_not_an_answer(self):
        (self.root / "a.pdf").write_text("a", encoding="utf-8")
        self.open(openclaw=[FILES, propose(act("move", "a.pdf", "b.pdf")), PASS])
        self.window.ask_user = lambda question, lines: self.window.worker.stop() or None
        self.window.add_paths([str(self.root)])
        self.window.input.setPlainText("정리")
        self.window.send()
        self.wait()
        self.assertEqual(self.requests()[0].status, "running")
        self.assertTrue((self.root / "a.pdf").exists())

    def test_interrupted_file_work_offers_only_undo(self):
        store = Store(self.data / "magent.db")
        rid = store.create("정리", Options(dir=str(self.root)))
        store.save_actions(rid, [ActionRow(0, "move", "a", "b", status="applying", sha256="x")])
        store.update(rid, status="applying")
        store.close()
        self.open()
        self.window.history.setCurrentRow(0)
        self.assertTrue(self.window.resume_button.isHidden())
        self.assertFalse(self.window.undo_button.isHidden())

    def test_busy_elsewhere_is_explained(self):
        with session._lock(self.data):
            self.send("의뢰")
        self.assertIn("다른 magent", self.window.notice.text())
        self.assertEqual(self.window.input.toPlainText(), "의뢰")

    def test_unexpected_error_is_shown_and_logged(self):
        self.open(openclaw=[RuntimeError("고장")])
        self.window.input.setPlainText("의뢰")
        self.window.send()
        self.wait()
        self.assertIn("예상하지 못한 오류", self.window.notice.text())
        self.assertIn("RuntimeError", (self.data / "gui.log").read_text(encoding="utf-8"))

    def test_only_one_request_at_a_time(self):
        self.open(hermes=["답"], openclaw=[PUBLIC, plan("text"), PASS])
        self.window.input.setPlainText("하나")
        self.window.send()
        self.window.input.setPlainText("둘")
        self.window.send()
        self.wait()
        self.assertEqual([r.text for r in self.requests()], ["하나"])

    def test_result_never_loads_resources_and_opens_only_web_links(self):
        self.open()
        view = self.window.result
        for url in ("file://server/share/a.png", "https://a.com/a.png", "C:/a.png"):
            self.assertIsNone(view.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(url)))
        with mock.patch("magent.gui.QDesktopServices.openUrl") as opened:
            for url in ("file:///C:/Windows/system32/calc.exe", "ms-settings:", "https://a.com/"):
                view.anchorClicked.emit(QUrl(url))
        self.assertEqual([c.args[0].toString() for c in opened.call_args_list], ["https://a.com/"])

    def test_model_text_is_not_treated_as_html(self):
        self.send("<b>굵게</b>", hermes=["<h1>제목</h1>"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertIn("<h1>", self.window.result.toPlainText())
        self.assertEqual(self.window.title.textFormat(), Qt.TextFormat.PlainText)

    def test_close_waits_for_file_work(self):
        (self.root / "a.pdf").write_text("a", encoding="utf-8")
        self.open(openclaw=[FILES, propose(act("move", "a.pdf", "b.pdf")), PASS], answers=[True])
        self.window.confirm_close = lambda: True
        real = os.rename

        def slow(*a):
            time.sleep(0.5)
            real(*a)
        self.window.add_paths([str(self.root)])
        self.window.input.setPlainText("정리")
        with mock.patch("magent.actions.os.rename", side_effect=slow):
            self.window.send()
            self.wait(lambda: self.window.worker.touching_files)
            self.window.close()
        self.assertTrue((self.root / "b.pdf").exists())
        self.assertNotEqual(self.requests()[0].status, "applying")

    def test_result_starts_at_top_and_keeps_scroll_when_unchanged(self):
        view = self.open().result
        self.window.show()
        self.window.pages.setCurrentIndex(1)
        long = "\n\n".join(f"문단 {i}" for i in range(300))
        view.show_markdown(long)
        app.processEvents()
        bar = view.verticalScrollBar()
        self.assertEqual(bar.value(), 0)
        bar.setValue(bar.maximum())
        view.show_markdown(long)
        self.assertEqual(bar.value(), bar.maximum())
        view.show_markdown(long + "\n\n끝")
        app.processEvents()
        self.assertEqual(bar.value(), 0)

    def test_long_names_stay_on_one_line(self):
        self.open()
        deep = self.dir / ("가" * 80) / ("나" * 80)
        deep.mkdir(parents=True)
        self.window.add_paths([str(deep)])
        chip = self.window.chips.itemAt(0).widget()
        self.assertNotIn("\n", chip.text())
        self.assertLess(chip.sizeHint().width(), 600)

    def finish_requests(self, *texts):
        """비공개 글쓰기 의뢰를 차례로 끝낸다. 목록에는 최근 것이 위에 온다."""
        self.open(openclaw=[r for _ in texts for r in (plan("text"), "답", PASS)])
        self.window.confirm_delete = lambda message: self.asked.append(message) or True
        self.discarded = []
        self.window.discard = lambda path: self.discarded.append(path) or True
        for text in texts:
            self.window._wants_private = True
            self.window._show_attachments()
            self.window.input.setPlainText(text)
            self.window.send()
            self.wait()

    def test_delete_removes_every_record(self):
        import sqlite3
        self.finish_requests("하나", "둘")
        rid = self.window.shown
        self.window.delete_selected()
        self.assertEqual([r.text for r in self.requests()], ["하나"])
        self.assertEqual([p.name for p in self.discarded], [rid])
        self.assertIsNone(self.window.shown)
        self.assertEqual(self.window.pages.currentIndex(), 0)
        for name in ("magent.db", "checkpoints.db"):
            db = sqlite3.connect(self.data / name)
            for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                columns = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
                key = next((c for c in ("request_id", "thread_id") if c in columns), "id")
                with self.subTest(table):
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {key}=?", (rid,)).fetchone()[0], 0)
            db.close()

    def test_new_request_after_delete_starts_fresh(self):
        self.finish_requests("하나")
        self.window.delete_selected()
        self.openclaw.replies = [plan("text"), "새 답", PASS]
        self.window._wants_private = True
        self.window._show_attachments()
        self.window.input.setPlainText("새 의뢰")
        self.window.send()
        self.wait()
        self.assertEqual(self.requests()[0].status, "done")
        self.assertIn("새 답", self.window.result.toPlainText())

    def test_delete_several_at_once(self):
        self.finish_requests("하나", "둘", "셋")
        self.window.history.item(0).setSelected(True)
        self.window.history.item(2).setSelected(True)
        self.window.delete_selected()
        self.assertEqual([r.text for r in self.requests()], ["둘"])
        self.assertIn("2개", self.asked[-1])

    def test_delete_needs_confirmation(self):
        self.finish_requests("하나")
        self.window.confirm_delete = lambda message: False
        self.window.delete_selected()
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(self.discarded, [])

    def test_delete_keeps_record_when_result_cannot_be_discarded(self):
        self.finish_requests("하나")
        self.window.discard = lambda path: False
        self.window.delete_selected()
        self.assertEqual(len(self.requests()), 1)
        self.assertIn("휴지통", self.window.notice.text())

    def test_delete_warns_when_undo_will_be_lost(self):
        self.organize(True)
        self.window.confirm_delete = lambda message: self.asked.append(message)
        self.window.delete_selected()
        self.assertIn("되돌릴 수 없", self.asked[-1])
        self.assertTrue((self.root / "b.pdf").exists())

    def start_and_hold(self, text="처리 중"):
        """의뢰를 하나 더 보내고 에이전트의 답을 기다리는 상태로 멈춰 둔다."""
        gate, real = threading.Event(), self.openclaw.run
        self.addCleanup(gate.set)
        self.openclaw.run = lambda *a: gate.wait(10) and real(*a)
        self.openclaw.replies = [plan("text"), "새 답", PASS]
        self.window._wants_private = True
        self.window._show_attachments()
        self.window.input.setPlainText(text)
        self.window.send()
        self.wait(lambda: self.window.worker.request_id)
        return gate

    def test_finished_request_can_be_deleted_while_another_works(self):
        self.finish_requests("하나", "둘")
        gate = self.start_and_hold()
        self.window.history.setCurrentRow(1)
        self.assertFalse(self.window.delete_button.isHidden())
        self.window.delete_selected()
        self.assertEqual([r.text for r in self.requests()], ["처리 중", "하나"])
        gate.set()
        self.wait()
        self.assertEqual([(r.text, r.status) for r in self.requests()], [("처리 중", "done"), ("하나", "done")])

    def test_working_request_is_left_out_of_deletion(self):
        self.finish_requests("하나", "둘")
        gate = self.start_and_hold()
        self.assertTrue(self.window.delete_button.isHidden())
        asked = len(self.asked)
        self.window.delete_selected()
        self.assertEqual((len(self.requests()), len(self.asked)), (3, asked))
        self.assertIn("중단", self.window.notice.text())
        self.window.history.selectAll()
        self.window.delete_selected()
        self.assertIn("2개", self.asked[-1])
        self.assertEqual([r.text for r in self.requests()], ["처리 중"])
        self.assertIn("중단", self.window.notice.text())
        gate.set()
        self.wait()
        self.assertEqual(self.requests()[0].status, "done")

    def test_selection_survives_progress_updates(self):
        self.finish_requests("하나", "둘", "셋")
        self.window.history.item(2).setSelected(True)
        self.window._on_said("진행")
        self.assertEqual([self.window.history.item(i).isSelected() for i in range(3)], [True, False, True])

    def test_request_used_by_another_magent_is_kept(self):
        self.finish_requests("하나", "둘")
        rid = self.requests()[1].id
        with session.request_lock(self.data, rid):
            self.window.history.selectAll()
            self.window.delete_selected()
        self.assertEqual([r.id for r in self.requests()], [rid])
        self.assertIn("중단", self.window.notice.text())

    def test_activity_shows_each_call(self):
        self.open(hermes=["답변"], openclaw=[PUBLIC, plan("text"), PASS])
        self.hermes.tools = [("web_search", "검색어")]
        self.window.input.setPlainText("알려줘")
        self.window.send()
        self.wait()
        table = self.window.calls
        self.assertEqual([table.item(r, 0).text() for r in range(5)], ["OpenClaw"] * 3 + ["Hermes", "OpenClaw"])
        self.assertEqual([table.item(r, 1).text() for r in range(5)], ["질문 판단", "공개 여부 판단", "계획", "작업", "검수"])
        self.assertEqual(table.item(4, 3).text(), "합격")
        table.setCurrentCell(3, 0)
        shown = self.window.call_detail.toPlainText()
        self.assertIn(self.hermes.prompts[0], shown)
        self.assertIn("답변", shown)
        self.assertIn("검색: 검색어", shown)
        self.assertIn("Hermes 1번", self.window.call_totals.text())

    def test_activity_updates_while_waiting_for_an_answer(self):
        self.open(hermes=["답변"], openclaw=[PUBLIC, plan("text"), PASS])
        gate, real = threading.Event(), self.hermes.run

        def run(prompt, web, timeout, on_tool=None):
            on_tool("web_search", "기다리는 검색")
            gate.wait(10)
            return real(prompt, web, timeout, on_tool)
        self.hermes.run = run
        self.addCleanup(gate.set)
        self.window.clock.setInterval(20)
        self.window.input.setPlainText("알려줘")
        self.window.send()
        self.wait(lambda: "기다리는 검색" in self.window.call_detail.toPlainText())
        self.assertIn("기다리는 중", self.window.calls.item(3, 3).text())
        self.window.calls.setCurrentCell(0, 0)
        gate.set()
        self.wait()
        self.assertEqual(self.window.calls.rowCount(), 5)
        self.assertEqual(self.window.calls.currentRow(), 0)

    def test_activity_changes_with_the_request(self):
        self.finish_requests("하나", "둘")
        self.window.history.setCurrentRow(1)
        self.assertEqual(self.window.calls.rowCount(), 4)
        self.assertIn("하나", self.window.call_detail.toPlainText())
        self.assertIn("외부로 보내지 않음", self.window.call_totals.text())

    def ask_for_food(self, reply):
        self.open(hermes=["김치찌개"], openclaw=[PUBLIC, plan("text"), PASS])
        self.openclaw.clarify = ['{"questions":["재료는?"]}']
        self.window.ask_questions = reply
        self.window.input.setPlainText("밥 차려줘")
        self.window.send()
        self.wait()

    def test_question_is_shown_and_answer_is_used(self):
        self.ask_for_food(lambda questions: self.asked.append(questions) or ["김치"])
        self.assertEqual(self.asked, [["재료는?"]])
        self.assertIn("김치", self.hermes.prompts[0])
        self.assertIn("재료는?", self.window.result.toPlainText())

    def test_stop_during_question_keeps_it_for_later(self):
        self.ask_for_food(lambda questions: self.window.worker.stop() or [""])
        self.assertEqual(self.requests()[0].status, "running")
        self.assertEqual(self.requests()[0].answers, [])

    def test_question_dialog(self):
        def answers_of(action):
            dialog = QuestionDialog(None, ["<b>재료는?</b>", "몇 명?"])
            self.assertEqual(dialog.labels[0].textFormat(), Qt.TextFormat.PlainText)
            QTimer.singleShot(0, lambda: action(dialog))
            dialog.exec()
            return dialog.answers()

        def fill(dialog):
            dialog.fields[0].setText(" 김치 ")
            dialog.accept()
        self.assertEqual(answers_of(fill), ["김치", ""])

        def fill_then_skip(dialog):
            dialog.fields[0].setText("김치")
            dialog.reject()
        self.assertEqual(answers_of(fill_then_skip), ["", ""])
