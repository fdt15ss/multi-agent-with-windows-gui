import unittest

from magent.report import render_result
from magent.store import Options, Request, Step


def request(**kw):
    base = dict(id="20261226-0001", text="의뢰", options=Options(), status="done", visibility="public",
                kind="write", context="", error="")
    return Request(**(base | kw))


def step(i=0, **kw):
    base = dict(index=i, goal="목표", mode="text", status="done", result=f"결과{i}", worker="hermes")
    return Step(**(base | kw))


CLAIMS = [{"text": "주장A", "url": "https://a.com", "quote": "q", "verdict": "확인"},
          {"text": "주장B", "url": "https://b.com", "quote": "q", "verdict": "근거 없음"},
          {"text": "주장C", "url": "https://c.com", "quote": "q", "verdict": "확인 불가"}]


class ReportTest(unittest.TestCase):
    def test_uses_last_completed_step(self):
        text = render_result(request(), [step(0), step(1)])
        self.assertIn("결과1", text)
        self.assertNotIn("결과0", text)

    def test_labels(self):
        self.assertIn("실험적", render_result(request(kind="other"), [step()]))
        self.assertIn("동일 모델 검수", render_result(request(visibility="private"), [step(worker="openclaw")]))
        self.assertIn("동일 모델 검수", render_result(request(), [step(worker="openclaw")]))
        self.assertIn("앞부분만 검수", render_result(request(), [step(data={"partial_review": True})]))
        self.assertIn("안내문", render_result(request(), [step(data={"notice": "안내문"})]))
        plain = render_result(request(), [step()])
        self.assertNotIn("실험적", plain)
        self.assertNotIn("동일 모델", plain)

    def test_public_text_without_research_is_labeled_unverified(self):
        self.assertIn("출처 자동 확인을 하지 않았습니다", render_result(request(), [step()]))
        researched = [step(0, mode="research", data={"claims": CLAIMS}), step(1)]
        self.assertNotIn("출처 자동 확인을 하지 않았습니다", render_result(request(), researched))

    def test_lists_sources_and_unconfirmed(self):
        text = render_result(request(kind="research"), [step(0, mode="research", data={"claims": CLAIMS}), step(1)])
        sources, unconfirmed = text.split("## 출처")[1].split("## 확인하지 못한 주장")
        self.assertIn("https://a.com", sources)
        self.assertNotIn("https://b.com", sources)
        self.assertIn("근거 없음", unconfirmed)
        self.assertIn("확인 불가", unconfirmed)

    def test_failure_is_never_called_complete(self):
        text = render_result(request(status="failed", error="검수 불합격"),
                             [step(0), step(1, status="failed", result="나쁜 초안")])
        self.assertTrue(text.startswith("# 실패"))
        self.assertIn("검수 불합격", text)
        self.assertIn("결과0", text)
        self.assertNotIn("완료", text)

    def test_failed_draft_is_marked(self):
        text = render_result(request(status="failed", error="x"), [step(0, status="failed", result="나쁜 초안")])
        self.assertIn("불합격한 초안", text)
        self.assertIn("나쁜 초안", text)

    def test_cancelled(self):
        self.assertTrue(render_result(request(status="cancelled", error="승인 안 함"), []).startswith("# 취소"))

    def test_dropped_claims_are_listed_once(self):
        data = {"claims": CLAIMS[:2], "dropped": [CLAIMS[1], CLAIMS[2]]}
        text = render_result(request(kind="research"), [step(0, mode="research", data=data)])
        self.assertEqual(text.count("주장B"), 1)
        self.assertIn("주장C", text)

    def test_cut_context_is_labeled(self):
        self.assertIn("자료 일부만 사용", render_result(request(), [step(data={"context_cut": True})]))

    def test_file_actions_stay_visible_before_text(self):
        text = render_result(request(kind="files"), [step(0, mode="files", result="이동 a → b"), step(1)])
        self.assertIn("이동 a → b", text)

    def test_undo_hint_only_while_it_can_be_undone(self):
        files = [step(mode="files", result="- 이동  a  →  b")]
        self.assertIn("magent undo 20261226-0001", render_result(request(kind="files"), files))
        undone = render_result(request(kind="files", status="cancelled", error="파일 작업을 되돌렸습니다."), files)
        self.assertNotIn("magent undo", undone)
        self.assertIn("취소하기 전까지의 결과", undone)
        nothing = [step(mode="files", result="바꿀 파일이 없습니다.")]
        self.assertNotIn("magent undo", render_result(request(kind="files"), nothing))
