import json
import unittest

from magent.activity import details, summarize, totals


def call(purpose="work", response="답", **kw):
    return dict(step_index=0, agent="hermes", purpose=purpose, ok=True, seconds=2.0, error="", prompt="지시",
                response=response, tools=[]) | kw


class ActivityTest(unittest.TestCase):
    def test_summaries_are_readable(self):
        for purpose, response, expected in (
                ("visibility", {"visibility": "public"}, "공개"),
                ("clarify", {"questions": []}, "질문 없음"),
                ("clarify", {"questions": ["a", "b"]}, "질문 2개"),
                ("plan", {"kind": "write", "steps": [{}, {}]}, "2단계"),
                ("review", {"verdict": "pass", "reason": ""}, "합격"),
                ("review", {"verdict": "fail", "reason": "출처 없음"}, "불합격: 출처 없음"),
                ("research", {"claims": [{}, {}, {}]}, "주장 3개"),
                ("verify", {"verdict": "의심"}, "의심"),
                ("propose", {"actions": [{}]}, "작업 1개")):
            with self.subTest(purpose):
                text = "```json\n" + json.dumps(response, ensure_ascii=False) + "\n```"
                self.assertEqual(summarize(call(purpose, text), False), expected)
        self.assertEqual(summarize(call(response="# 제목\n\n본문"), False), "# 제목 본문")

    def test_unexpected_answers_fall_back_to_text(self):
        for response in ("[1]", '{"steps": 3}', '{"claims": null}', "아무 말"):
            for purpose in ("plan", "research", "review", "visibility"):
                with self.subTest((purpose, response)):
                    self.assertEqual(summarize(call(purpose, response), False), response)

    def test_state_of_unfinished_failed_and_old_calls(self):
        self.assertEqual(summarize(call(ok=None, response=None), True), "답을 기다리는 중…")
        self.assertEqual(summarize(call(ok=None, response=None), False), "중단됨")
        self.assertEqual(summarize(call(ok=False, error="시간 초과"), False), "오류: 시간 초과")
        self.assertEqual(summarize(call(prompt=None, response=None), False), "")

    def test_details(self):
        text = details(call(tools=[["web_search", "검색어"], ["web_extract", "https://a.com/"]]))
        for part in ("지시", "답", "검색: 검색어", "페이지 열기: https://a.com/"):
            self.assertIn(part, text)
        self.assertIn("저장하지 않았습니다", details(call(prompt=None, response=None)))
        self.assertIn("시간 초과", details(call(ok=False, error="시간 초과")))
        self.assertNotIn("\x1b", details(call(response="\x1b[2J")))

    def test_totals(self):
        calls = [call(), call(agent="openclaw", seconds=3.0), call(agent="openclaw", ok=None, seconds=None)]
        self.assertEqual(totals(calls, "public"), "Hermes 1번 · 2초     OpenClaw 2번 · 3초")
        self.assertIn("외부로 보내지 않음", totals(calls[1:], "private"))
        self.assertNotIn("외부로", totals(calls, "private"))
        self.assertNotIn("외부로", totals([], None))
