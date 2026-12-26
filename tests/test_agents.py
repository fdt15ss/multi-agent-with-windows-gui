import json
import os
import unittest
from unittest import mock

import httpx

from magent.agents import HermesAgent, OpenClawAgent, make_client
from magent.config import AgentConfig

HERMES = AgentConfig("http://127.0.0.1:8642/p/magent", "hermes-agent", "KEY")
OPENCLAW = AgentConfig("http://127.0.0.1:19789", "openclaw", "KEY")


def ok(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def event(data, name=""):
    return (f"event: {name}\n" if name else "") + f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n"


def delta(content=None, finish=None, **extra):
    fields = extra | ({} if content is None else {"content": content})
    return event({"choices": [{"index": 0, "delta": fields, "finish_reason": finish}]})


def tool(name, label, status="running"):
    return event({"tool": name, "label": label, "status": status}, "hermes.tool.progress")


def sse(*parts):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(parts).encode())


END = delta(finish="stop") + event("[DONE]")


class AgentsTest(unittest.TestCase):
    def client(self, reply):
        self.requests = []

        def handler(request):
            self.requests.append(request)
            if isinstance(reply, Exception):
                raise reply
            return reply

        client = httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        return client

    def ask(self, reply, prompt="질문"):
        return OpenClawAgent(OPENCLAW, self.client(reply)).run(prompt, False, 300)

    def stream(self, *parts, prompt="질문"):
        self.tools = []
        reply = parts[0] if isinstance(parts[0], (httpx.Response, Exception)) else sse(*parts)
        return HermesAgent(HERMES, self.client(reply)).run(prompt, True, 180, lambda *t: self.tools.append(t))

    def test_request_shape(self):
        result = self.ask(ok(" 답\n"), '안녕 "따옴표"\n둘째 줄')
        request = self.requests[0]
        self.assertEqual(str(request.url), "http://127.0.0.1:19789/v1/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer KEY")
        self.assertEqual(json.loads(request.content), {
            "model": "openclaw", "stream": False, "temperature": 0,
            "messages": [{"role": "user", "content": '안녕 "따옴표"\n둘째 줄'}]})
        self.assertEqual((result.ok, result.text), (True, "답"))

    def test_openclaw_refuses_web(self):
        result = OpenClawAgent(OPENCLAW, self.client(ok("답"))).run("질문", True, 300)
        self.assertFalse(result.ok)
        self.assertEqual(self.requests, [])

    def test_retryable_errors(self):
        for reply in (httpx.Response(429), httpx.Response(500), httpx.Response(503),
                      httpx.ReadTimeout("t"), httpx.ConnectError("c")):
            with self.subTest(reply):
                for result in (self.ask(reply), self.stream(reply)):
                    self.assertEqual((result.ok, result.retryable), (False, True))
                    self.assertTrue(result.error)

    def test_permanent_errors(self):
        for code in (400, 401, 404):
            with self.subTest(code):
                for result in (self.ask(httpx.Response(code)), self.stream(httpx.Response(code))):
                    self.assertEqual((result.ok, result.retryable), (False, False))
        self.assertIn("magent doctor", self.ask(httpx.Response(401)).error)

    def test_blank_or_malformed_body_is_failure(self):
        for reply in (ok(""), ok(" \n"), ok(None), httpx.Response(200, json={"choices": []}),
                      httpx.Response(200, json=[]), httpx.Response(200, text="oops")):
            with self.subTest(reply.text):
                self.assertFalse(self.ask(reply).ok)

    def test_errors_never_contain_key(self):
        self.assertNotIn("KEY", self.ask(httpx.Response(500, text="Bearer KEY")).error)

    def test_environment_proxy_is_ignored(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://10.0.0.1:1"}), make_client() as client:
            self.assertFalse(client.trust_env)
            self.assertFalse(client.follow_redirects)

    def test_cut_off_answer_is_failure(self):
        body = {"choices": [{"message": {"content": "중간까지"}, "finish_reason": "length"}]}
        self.assertFalse(self.ask(httpx.Response(200, json=body)).ok)

    def test_lone_surrogates_are_replaced(self):
        body = b'{"choices":[{"message":{"content":"a\\ud800b"}}]}'
        self.ask(httpx.Response(200, content=body)).text.encode("utf-8")

    def test_hermes_stream_is_joined_and_tools_are_reported(self):
        result = self.stream(delta(role="assistant"), ": keepalive\n\n", delta(reasoning_content="생각"),
                             delta("검색해 보겠습니다."), tool("web_search", "검색어"), tool("web_search", "", "completed"),
                             tool("web_extract", "https://a.com/"), delta(" 최종"), delta(" 답\n"), END)
        self.assertEqual((result.ok, result.text), (True, "최종 답"))
        self.assertEqual(self.tools, [("web_search", "검색어"), ("web_extract", "https://a.com/")])
        body = json.loads(self.requests[0].content)
        self.assertTrue(body["stream"])
        self.assertEqual(str(self.requests[0].url), "http://127.0.0.1:8642/p/magent/v1/chat/completions")
        self.assertEqual(self.requests[0].headers["authorization"], "Bearer KEY")

    def test_broken_streams_are_failures(self):
        for name, parts, retryable in (
                ("끊김", [delta("중간")], True), ("오류", [delta("중간"), delta(finish="error"), event("[DONE]")], True),
                ("길이", [delta("중간"), delta(finish="length")], False), ("빈 답", [END], True),
                ("깨짐", ["data: {oops\n\n"], False), ("형식", [event([1])], False)):
            with self.subTest(name):
                result = self.stream(*parts)
                self.assertEqual((result.ok, result.text, result.retryable), (False, "", retryable))

    def test_stream_has_a_total_time_limit(self):
        ticks = iter(range(0, 100000, 50))
        with mock.patch("magent.agents.time.monotonic", side_effect=lambda: next(ticks)):
            result = self.stream(*[delta("가")] * 20, END)
        self.assertIn("시간 초과", result.error)
