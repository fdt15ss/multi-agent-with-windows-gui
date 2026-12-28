import json

from magent.prompts import Claim
from magent.research import citation_problem, verify_claims
from magent.sources import SourcePage
from magent.store import Options
from tests.test_orchestrator import DOWN, PASS, PUBLIC, FlowCase, plan


def claims(*names):
    return json.dumps({"claims": [{"text": f"주장{n}", "url": f"https://e.com/{n}", "quote": f"근거{n}"} for n in names]},
                      ensure_ascii=False)


def verdict(v):
    return json.dumps({"verdict": v}, ensure_ascii=False)


OK, BAD, NONE = verdict("확인"), verdict("의심"), verdict("근거 없음")
RESEARCH = plan("research", kind="research")


class ResearchTest(FlowCase):
    def go(self, hermes, openclaw, down=(), **kw):
        fetch = lambda url: SourcePage(False, "", "404") if url[-1] in down else SourcePage(True, "본문", "")
        return self.run_flow(hermes=hermes, openclaw=[PUBLIC, *openclaw], fetch=fetch, **kw)

    def verdicts(self):
        return [(c["text"], c["verdict"]) for c in self.store.steps(self.rid)[0].data["claims"]]

    def test_unreachable_source_is_unverifiable_without_judging(self):
        out = verify_claims([Claim("a", "https://e.com", "q")], lambda u: SourcePage(False, "", "x"), None)
        self.assertEqual(out[0].verdict, "확인 불가")

    def test_same_url_is_fetched_once(self):
        seen = []
        fetch = lambda u: seen.append(u) or SourcePage(True, "본문", "")
        verify_claims([Claim("a", "https://e.com", "q"), Claim("b", "https://e.com", "r")], fetch, lambda c, t: "확인")
        self.assertEqual(len(seen), 1)

    def test_all_confirmed(self):
        self.assertEqual(self.go([claims("A")], [RESEARCH, OK]), "done")
        self.assertIn("https://e.com/A", self.store.steps(self.rid)[0].result)

    def test_only_bad_claims_are_reworked_once(self):
        self.assertEqual(self.go([claims("A", "B"), claims("C")], [RESEARCH, OK, BAD, OK]), "done")
        self.assertIn("주장B", self.hermes.prompts[1])
        self.assertNotIn("근거A", self.hermes.prompts[1])
        self.assertEqual(self.verdicts(), [("주장A", "확인"), ("주장C", "확인")])

    def test_remaining_bad_claims_leave_body_but_step_passes(self):
        self.assertEqual(self.go([claims("A", "B"), claims("B")], [RESEARCH, OK, NONE, NONE]), "done")
        self.assertNotIn("주장B", self.store.steps(self.rid)[0].result)
        self.assertEqual(self.verdicts(), [("주장A", "확인"), ("주장B", "근거 없음")])

    def test_unverifiable_alone_does_not_trigger_rework(self):
        self.assertEqual(self.go([claims("A", "B")], [RESEARCH, OK], down="B"), "done")
        self.assertEqual(self.verdicts()[1], ("주장B", "확인 불가"))

    def test_no_confirmed_claim_fails(self):
        self.assertEqual(self.go([claims("A"), claims("A")], [RESEARCH], down="A"), "failed")
        self.assertIn("확인된 주장이 없습니다", self.error())

    def test_research_never_falls_back_to_openclaw(self):
        self.assertEqual(self.go([DOWN, DOWN], [RESEARCH]), "failed")
        self.assertEqual(self.ui.questions, [])

    def test_text_after_research_must_cite_only_confirmed_urls(self):
        both = plan("research", "text", kind="research")
        status = self.go([claims("A"), "정리 https://made.up/x", "정리 (https://e.com/A)."], [both, OK, PASS])
        self.assertEqual(status, "done")
        self.assertIn("https://made.up/x", self.hermes.prompts[2])

    def test_text_after_research_without_any_source_fails(self):
        both = plan("research", "text", kind="research")
        self.assertEqual(self.go([claims("A"), "출처 없는 글", "출처 없는 글"], [both, OK]), "failed")

    def test_empty_rework_keeps_confirmed_claims(self):
        self.assertEqual(self.go([claims("A", "B"), '{"claims":[]}'], [RESEARCH, OK, BAD]), "done")
        step = self.store.steps(self.rid)[0]
        self.assertIn("주장A", step.result)
        self.assertEqual([c["text"] for c in step.data["dropped"]], ["주장B"])

    def test_outage_during_rework_keeps_confirmed_claims(self):
        self.assertEqual(self.go([claims("A", "B"), DOWN, DOWN], [RESEARCH, OK, BAD]), "done")

    def test_citation_next_to_korean_text(self):
        known = {"https://a.com/x"}
        for text in ("https://a.com/x에서", "(https://a.com/x)", "https://a.com/x。", "https://a.com/x/", "<https://a.com/x>,"):
            with self.subTest(text):
                self.assertEqual(citation_problem(text, known), "")
        self.assertTrue(citation_problem("https://a.com/xy", known))

    def test_citation_distinguishes_korean_and_parenthesized_pages(self):
        wiki = "https://ko.wikipedia.org/wiki/"
        encoded = wiki + "%ED%95%9C%EA%B5%AD"  # 한국
        for text, known in ((f"({wiki}한국)", wiki + "한국"), (f"{wiki}한국.", encoded), (f"[글]({encoded})", wiki + "한국"),
                            (f"({wiki}수은_(원소))에서", wiki + "수은_(원소)"), ("https://a.com에서", "https://a.com/"),
                            ("**https://a.com/x**에서", "https://a.com/x"), ("https://a.com/x(공식 문서)", "https://a.com/x"),
                            ("**https://a.com/**에서", "https://a.com/"), (f"**{wiki}한국**에서", wiki + "한국"),
                            (f"({encoded.lower()})", wiki.lower() + "한국"), ("'https://a.com/x'에서", "https://a.com/x")):
            with self.subTest(text):
                self.assertEqual(citation_problem(text, {known}), "")
        for text, known in ((wiki + "없는문서", wiki + "한국"), (wiki + "한국사", wiki + "한국"), (wiki + "한국", wiki),
                            (wiki + "수은_(행성)", wiki + "수은_(원소)"), (wiki + "Mercury_(element)", wiki + "Mercury"),
                            ("https://a.com/x.html", "https://a.com/x"),
                            ("https://a.com/?q=%B0%A1", "https://a.com/?q=%C7%D1"),  # EUC-KR
                            (wiki + "C%EC%96%B8%EC%96%B4", wiki + "C"), (encoded + "%EC%82%AC", wiki + "한국"),
                            ("https://a.com/Valentine%E2%80%99s-day", "https://a.com/Valentine"),
                            ("https://a.com/Moore's_law", "https://a.com/Moore"),
                            ("https://a.com/Moore’s_law", "https://a.com/Moore")):
            with self.subTest(text):
                self.assertIn(text.rstrip(")"), citation_problem(text, {known}))

    def test_longer_confirmed_url_is_not_mistaken_for_shorter_one(self):
        known = {"https://a.com", "https://a.com/x"}
        self.assertEqual(citation_problem("https://a.com/x https://a.com", known), "")
        self.assertIn("https://a.com/y", citation_problem("https://a.com/x https://a.com/y", known))

    def test_confirmed_urls_joined_by_comma(self):
        known = {"https://a.com/x", "https://b.com/long"}
        for text in ("https://a.com/x,https://b.com/long", "https://b.com/long,https://a.com/x"):
            with self.subTest(text):
                self.assertEqual(citation_problem(text, known), "")
        self.assertIn("https://c.com", citation_problem("https://a.com/x,https://c.com", known))
