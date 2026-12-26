"""어느 지점에서 꺼져도 이어서 끝낼 수 있는지 확인한다."""
import json

from langgraph.checkpoint.memory import InMemorySaver

from magent.agents import AgentResult
from magent.orchestrator import Orchestrator
from magent.store import Options
from tests.fakes import CLARIFY, FakeUI
from tests.test_actions import act, snapshot
from tests.test_orchestrator import PASS, PUBLIC, FlowCase, plan


class RuleAgent:
    """프롬프트의 종류를 보고 답하므로 몇 번 호출돼도 된다."""

    def __init__(self, name, plan_reply, actions=()):
        self.name, self.plan_reply, self.actions, self.prompts = name, plan_reply, list(actions), []

    def run(self, prompt, web, timeout, on_tool=None):
        self.prompts.append(prompt)
        for mark, reply in ((CLARIFY, '{"questions":["언제?"]}'), ("보내도 되는지", PUBLIC), ("계획을 세운다", self.plan_reply), ("검수한다", PASS),
                            ("작업 목록을 제안한다", json.dumps({"actions": self.actions}))):
            if mark in prompt:
                return AgentResult(True, reply, "", 0.1)
        return AgentResult(True, "초안", "", 0.1)


class CrashingSaver(InMemorySaver):
    crash_at = None
    count = 0

    def put(self, *a, **k):
        self.count += 1
        if self.count == self.crash_at:
            raise KeyboardInterrupt
        return super().put(*a, **k)


class RecoveryTest(FlowCase):
    def build(self, plan_reply, actions=(), answers=()):
        self.openclaw = RuleAgent("openclaw", plan_reply, actions)
        self.hermes = RuleAgent("hermes", plan_reply)
        self.ui = FakeUI(answers)
        self.ui.replies = [["내일"]]
        return Orchestrator(self.store, self.hermes, self.openclaw, self.ui, self.saver,
                            trash_dir=self.dir / "trash", sleep=self.slept.append)

    def crash(self, at, options, *build):
        self.saver = CrashingSaver()
        self.saver.crash_at = at
        orch = self.build(*build)
        self.rid = orch.submit("의뢰", options)
        try:
            orch.execute(self.rid)
        except KeyboardInterrupt:
            return True
        return False

    def test_text_request_resumes_from_every_checkpoint(self):
        at = 1
        while self.crash(at, Options(), plan("text", "text")):
            with self.subTest(at):
                self.assertEqual(self.build(plan("text", "text")).execute(self.rid), "done")
            at += 1
        self.assertGreater(at, 8)

    def test_files_request_never_reapplies_after_undo(self):
        at, undone = 1, 0
        while True:
            root = self.dir / f"r{at}"
            root.mkdir()
            (root / "a.pdf").write_text("a", encoding="utf-8")
            before = snapshot(root)
            build = (plan("files", kind="files"), [act("move", "a.pdf", "b.pdf")], [True])
            if not self.crash(at, Options(dir=str(root)), *build):
                break
            with self.subTest(at):
                if snapshot(root) != before:
                    self.assertEqual(self.build(*build[:2]).undo(self.rid), [])
                    status = self.build(*build[:2]).execute(self.rid)
                    self.assertEqual((status, snapshot(root)), ("cancelled", before))
                    undone += 1
                else:
                    self.assertEqual(self.build(*build).execute(self.rid), "done")
            at += 1
        self.assertGreater(undone, 0)
