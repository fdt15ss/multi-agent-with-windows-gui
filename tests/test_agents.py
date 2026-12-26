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
        return HermesAgent(HERMES, self.client(reply)).run(prompt, True, 180)

    def test_request_shape(self):
        result = self.ask(ok(" 답\n"), '안녕 "따옴표"\n둘째 줄')
        request = self.requests[0]
        self.assertEqual(str(request.url), "http://127.0.0.1:8642/p/magent/v1/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer KEY")
        self.assertEqual(json.loads(request.content), {
            "model": "hermes-agent", "stream": False,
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
                result = self.ask(reply)
                self.assertEqual((result.ok, result.retryable), (False, True))
                self.assertTrue(result.error)

    def test_permanent_errors(self):
        for code in (400, 401, 404):
            with self.subTest(code):
                result = self.ask(httpx.Response(code))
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
