import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from langgraph.checkpoint.memory import InMemorySaver
from langsmith.utils import tracing_is_enabled

from magent.agents import AgentResult
from magent.orchestrator import Orchestrator, Paused
from magent.store import Options, Store
from tests.fakes import FakeAgent, FakeUI

PUBLIC = '{"visibility":"public"}'
PASS = '{"verdict":"pass","reason":""}'
DOWN = AgentResult(False, "", "연결 실패", 0.1, retryable=True)
REFUSED = AgentResult(False, "", "키 거부", 0.1)


def fail(reason="출처 없음"):
    return json.dumps({"verdict": "fail", "reason": reason}, ensure_ascii=False)


def plan(*modes, kind="write"):
    return json.dumps({"kind": kind, "steps": [{"goal": f"목표{i}", "mode": m} for i, m in enumerate(modes)]})


class FlowCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = Store(self.dir / "m.db")
        self.addCleanup(self.store.close)
        self.saver = InMemorySaver()
        self.slept = []

    def make(self, hermes=(), openclaw=(), answers=(), **kw):
        self.hermes, self.openclaw = FakeAgent("hermes", hermes), FakeAgent("openclaw", openclaw)
        self.ui = FakeUI(answers)
        self.orch = Orchestrator(self.store, self.hermes, self.openclaw, self.ui,
                                 checkpointer=self.saver, sleep=self.slept.append, **kw)
        return self.orch

    def run_flow(self, text="의뢰", options=Options(), **kw):
        self.make(**kw)
        self.rid = self.orch.submit(text, options)
        return self.orch.execute(self.rid)

    def purposes(self):
        return [(c["agent"], c["purpose"]) for c in self.store.calls(self.rid)
                if c["purpose"] != "clarify"]

    def error(self):
        return self.store.get(self.rid).error


class OrchestratorTest(FlowCase):
    def test_public_text_uses_hermes_then_openclaw(self):
        status = self.run_flow(hermes=["초안"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertEqual(status, "done")
        self.assertEqual(self.purposes(), [("openclaw", "visibility"), ("openclaw", "plan"),
                                           ("hermes", "work"), ("openclaw", "review")])
        step = self.store.steps(self.rid)[0]
        self.assertEqual((step.status, step.result, step.worker), ("done", "초안", "hermes"))

    def test_next_step_receives_previous_result(self):
        self.run_flow(hermes=["첫 결과물", "둘째"], openclaw=[PUBLIC, plan("text", "text"), PASS, PASS])
        self.assertIn("첫 결과물", self.hermes.prompts[1])

    def test_private_never_calls_hermes_on_any_failure(self):
        cases = {
            "정상": ["결과", PASS],
            "작업 실패": [REFUSED],
            "검수 불합격": ["결과", fail(), "결과", fail()],
        }
        for name, replies in cases.items():
            with self.subTest(name):
                self.run_flow(options=Options(private=True), openclaw=[plan("text"), *replies])
                self.assertEqual(self.hermes.prompts, [])
        with self.subTest("응답 없음"), self.assertRaises(Paused):
            self.run_flow(options=Options(private=True), openclaw=[plan("text"), DOWN, DOWN])
        self.assertEqual(self.hermes.prompts, [])
        with self.subTest("계획 형식 오류"):
            self.run_flow(options=Options(private=True), openclaw=["x", "x", "결과", PASS])
            self.assertEqual(self.hermes.prompts, [])

    def test_unsure_asks_and_no_means_private(self):
        status = self.run_flow(answers=[False], openclaw=['{"visibility":"unsure"}', plan("text"), "결과", PASS])
        self.assertEqual((status, self.hermes.prompts), ("done", []))
        self.assertEqual(self.store.get(self.rid).visibility, "private")

    def test_question_is_not_repeated_work(self):
        self.run_flow(answers=[True], hermes=["초안"], openclaw=['{"visibility":"unsure"}', plan("text"), PASS])
        self.assertEqual([p for _, p in self.purposes()].count("visibility"), 1)
        self.assertEqual(len(self.ui.questions), 1)

    def test_one_rework_then_failed(self):
        status = self.run_flow(hermes=["초안", "초안2"], openclaw=[PUBLIC, plan("text", "text"), fail(), fail()])
        self.assertEqual(status, "failed")
        self.assertEqual(len(self.hermes.prompts), 2)
        self.assertIn("출처 없음", self.hermes.prompts[1])
        self.assertEqual([s.status for s in self.store.steps(self.rid)], ["failed", "pending"])
        self.assertIn("출처 없음", self.error())

    def test_format_retry_is_separate_from_rework(self):
        status = self.run_flow(hermes=["초안", "초안2"],
                               openclaw=[PUBLIC, plan("text"), "엉망", fail(), "엉망", PASS])
        self.assertEqual(status, "done")

    def test_bad_plan_twice_becomes_single_step(self):
        self.run_flow("원문 의뢰", hermes=["초안"], openclaw=[PUBLIC, "x", "x", PASS])
        step, = self.store.steps(self.rid)
        self.assertEqual((step.goal, step.mode, self.store.get(self.rid).kind), ("원문 의뢰", "text", "other"))

    def test_private_research_becomes_text_with_notice(self):
        self.run_flow(options=Options(private=True), openclaw=[plan("research", kind="research"), "결과", PASS])
        step, = self.store.steps(self.rid)
        self.assertEqual(step.mode, "text")
        self.assertIn("웹 조사", step.data["notice"])

    def test_public_research_kind_gets_research_first(self):
        self.make(openclaw=[plan("text", "text", kind="research")])
        self.rid = self.orch.submit("의뢰", Options())
        self.store.update(self.rid, visibility="public")
        self.orch.make_plan(self.rid)
        self.assertEqual([s.mode for s in self.store.steps(self.rid)], ["research", "text"])

    def test_files_plan_is_merged_to_one_step(self):
        self.make(openclaw=[plan("text", "files", kind="files")])
        self.rid = self.orch.submit("정리", Options(dir=str(self.dir)))
        self.store.update(self.rid, visibility="private")
        self.orch.make_plan(self.rid)
        step, = self.store.steps(self.rid)
        self.assertEqual((step.mode, step.goal), ("files", "정리"))

    def test_files_without_dir_fails_with_guidance(self):
        status = self.run_flow(openclaw=[PUBLIC, plan("files", kind="files")])
        self.assertEqual((status, self.hermes.prompts), ("failed", []))
        self.assertIn("--dir", self.error())

    def test_hermes_failure_waits_then_offers_openclaw(self):
        status = self.run_flow(hermes=[DOWN, DOWN], answers=[True], openclaw=[PUBLIC, plan("text"), "대신", PASS])
        self.assertEqual((status, self.slept), ("done", [10]))
        self.assertEqual(self.store.steps(self.rid)[0].worker, "openclaw")

    def test_declined_fallback_fails(self):
        status = self.run_flow(hermes=[DOWN, DOWN], answers=[False], openclaw=[PUBLIC, plan("text")])
        self.assertEqual(status, "failed")
        self.assertIn("연결 실패", self.error())

    def test_permanent_error_is_not_retried(self):
        self.run_flow(hermes=[REFUSED], answers=[False], openclaw=[PUBLIC, plan("text")])
        self.assertEqual(self.run_flow(openclaw=[REFUSED]), "failed")
        self.assertEqual(self.slept, [])

    def test_failed_hermes_check_prevents_the_call(self):
        status = self.run_flow(answers=[False], openclaw=[PUBLIC, plan("text")],
                               check_hermes=lambda: "켜진 도구: terminal")
        self.assertEqual((status, self.hermes.prompts), ("failed", []))
        self.assertIn("terminal", self.error())

    def test_openclaw_unavailable_never_falls_back_to_hermes(self):
        with self.assertRaisesRegex(Paused, "Ollama"):
            self.run_flow(openclaw=[DOWN, DOWN])
        self.assertEqual((self.store.list()[0].status, self.hermes.prompts), ("running", []))

    def test_openclaw_is_retried_once(self):
        status = self.run_flow(hermes=["초안"], openclaw=[PUBLIC, plan("text"), DOWN, PASS])
        self.assertEqual((status, self.slept), ("done", [10]))

    def test_permanent_error_after_retry_fails(self):
        self.assertEqual(self.run_flow(openclaw=[DOWN, REFUSED]), "failed")
        self.assertEqual(self.slept, [10])
        self.assertIn("키 거부", self.error())

    def test_resume_remembers_the_accepted_fallback(self):
        self.make(hermes=[DOWN, DOWN], answers=[True], openclaw=[PUBLIC, plan("text"), DOWN, DOWN])
        self.rid = self.orch.submit("의뢰", Options())
        with self.assertRaises(Paused):
            self.orch.execute(self.rid)
        self.make(openclaw=["대신", PASS])
        self.assertEqual(self.orch.execute(self.rid), "done")
        self.assertEqual((self.hermes.prompts, self.ui.questions), ([], []))
        self.assertEqual(self.store.steps(self.rid)[0].worker, "openclaw")

    def test_openclaw_outage_keeps_finished_work_for_resume(self):
        self.make(hermes=["첫 결과", "둘째 결과"], openclaw=[PUBLIC, plan("text", "text"), PASS, DOWN, DOWN])
        self.rid = self.orch.submit("의뢰", Options())
        with self.assertRaises(Paused):
            self.orch.execute(self.rid)
        self.assertEqual([s.status for s in self.store.steps(self.rid)], ["done", "pending"])
        self.make(openclaw=[PASS])  # 검수만 다시 한다
        self.assertEqual(self.orch.execute(self.rid), "done")
        self.assertEqual([s.result for s in self.store.steps(self.rid)], ["첫 결과", "둘째 결과"])

    def test_resume_skips_finished_steps(self):
        self.make(hermes=["첫 결과", KeyboardInterrupt()], openclaw=[PUBLIC, plan("text", "text"), PASS])
        self.rid = self.orch.submit("의뢰", Options())
        with self.assertRaises(KeyboardInterrupt):
            self.orch.execute(self.rid)
        self.assertEqual(self.store.get(self.rid).status, "running")
        self.make(hermes=["둘째 결과"], openclaw=[PASS])
        self.assertEqual(self.orch.execute(self.rid), "done")
        self.assertIn("목표1", self.hermes.prompts[0])
        self.assertEqual([s.result for s in self.store.steps(self.rid)], ["첫 결과", "둘째 결과"])

    def test_resume_after_interrupt_in_first_call(self):
        self.make(openclaw=[KeyboardInterrupt()])
        self.rid = self.orch.submit("의뢰", Options())
        with self.assertRaises(KeyboardInterrupt):
            self.orch.execute(self.rid)
        self.make(hermes=["초안"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertEqual(self.orch.execute(self.rid), "done")

    def test_finished_request_is_not_run_again(self):
        self.run_flow(hermes=["초안"], openclaw=[PUBLIC, plan("text"), PASS])
        self.assertEqual(self.orch.execute(self.rid), "done")

    def test_tracing_is_forced_off(self):
        seen = []
        with mock.patch.dict(os.environ, {"LANGSMITH_TRACING": "true", "LANGCHAIN_TRACING_V2": "true"}):
            self.make(openclaw=[plan("text"), "결과", PASS])
            original = self.openclaw.run
            self.openclaw.run = lambda *a: (seen.append(tracing_is_enabled()), original(*a))[1]
            self.orch.execute(self.orch.submit("비밀", Options(private=True)))
        self.assertEqual(len(seen), 4)  # 질문 판단, 계획, 작업, 검수
        self.assertFalse(any(seen))

    def test_long_attachment_is_summarized_locally(self):
        path = self.dir / "a.md"
        path.write_text("가" * 25000, encoding="utf-8")
        status = self.run_flow(options=Options(files=(str(path),)),
                               openclaw=["요약1", "요약2", "요약3", plan("text"), "결과", PASS])
        self.assertEqual((status, self.hermes.prompts), ("done", []))
        self.assertEqual([p for _, p in self.purposes()].count("summary"), 3)
        self.assertIn("요약2", self.store.get(self.rid).context)

    def test_short_attachment_is_used_as_is(self):
        path = self.dir / "a.md"
        path.write_text("원문 내용", encoding="utf-8")
        self.run_flow(options=Options(files=(str(path),)), openclaw=[plan("text"), "결과", PASS])
        self.assertIn("원문 내용", self.openclaw.prompts[1])

    def test_context_is_limited(self):
        self.run_flow(hermes=["가" * 50000, "나" * 50000], openclaw=[PUBLIC, plan("text", "text"), PASS, PASS])
        self.assertLess(len(self.hermes.prompts[1]), 14000)
        self.assertLess(max(map(len, self.openclaw.prompts)), 20000)
        self.assertTrue(self.store.steps(self.rid)[0].data["partial_review"])

    def attach(self, *texts):
        paths = []
        for i, text in enumerate(texts):
            paths.append(self.dir / f"f{i}.md")
            paths[-1].write_text(text, encoding="utf-8")
        return tuple(map(str, paths))

    def test_several_attachments_over_the_limit_are_summarized(self):
        files = self.attach("가" * 9000, "나" * 9000, "다" * 9000)
        self.run_flow(options=Options(files=files), openclaw=["요약A", "요약B", "요약C", plan("text"), "결과", PASS])
        work = self.openclaw.prompts[4]
        for word in ("요약A", "요약B", "요약C"):
            self.assertIn(word, work)

    def test_long_summaries_are_summarized_again(self):
        files = self.attach("가" * 30000)
        self.run_flow(options=Options(files=files),
                      openclaw=["나" * 7000, "나" * 7000, "나" * 7000, "짧게1", "짧게2", "짧게3", plan("text"), "결과", PASS])
        self.assertIn("짧게3", self.store.get(self.rid).context)

    def test_newest_previous_result_is_kept_and_cut_is_reported(self):
        self.run_flow(hermes=["가" * 9000, "둘째 결과", "셋째"],
                      openclaw=[PUBLIC, plan("text", "text", "text"), PASS, PASS, PASS])
        self.assertIn("둘째 결과", self.hermes.prompts[2])
        self.assertTrue(self.store.steps(self.rid)[2].data["context_cut"])

    def test_calls_keep_what_was_sent_and_received(self):
        self.run_flow(hermes=["답변"], openclaw=[PUBLIC, "형식이 틀린 답", plan("text"), PASS])
        calls = [c for c in self.store.calls(self.rid) if c["purpose"] != "clarify"]
        self.assertEqual([c["prompt"] for c in calls if c["agent"] == "hermes"], self.hermes.prompts)
        self.assertEqual([c["prompt"] for c in calls if c["agent"] == "openclaw"], self.openclaw.prompts)
        self.assertEqual([c["ok"] for c in calls], [True, False, True, True, True])
        self.assertEqual(calls[1]["response"], "형식이 틀린 답")
        self.assertIn("형식 오류", calls[1]["error"])

    def test_interrupted_call_is_marked(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_flow(hermes=[KeyboardInterrupt()], openclaw=[PUBLIC, plan("text")])
        self.assertEqual((self.store.calls(self.rid)[-1]["ok"], self.store.calls(self.rid)[-1]["error"]), (False, "중단됨"))
