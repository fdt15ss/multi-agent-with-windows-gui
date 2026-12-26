import unittest

import httpx

from magent.config import AgentConfig, Config
from magent.health import doctor, ensure_ready

CONFIG = Config(AgentConfig("http://127.0.0.1:8642/p/magent", "hermes-agent", "HK"),
                AgentConfig("http://127.0.0.1:19789", "openclaw", "OK"))


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.up = True
        self.tools = ["web"]
        self.check_keys = True
        self.ports = []
        self.wakes = 0
        self.slept = []
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))
        self.addCleanup(self.client.close)

    def handle(self, request):
        self.ports.append(request.url.port)
        if not self.up:
            raise httpx.ConnectError("down")
        if request.url.path == "/health":
            return httpx.Response(200)
        key = {8642: "HK", 19789: "OK"}[request.url.port]
        if self.check_keys and request.headers["authorization"] != f"Bearer {key}":
            return httpx.Response(401)
        return httpx.Response(200, json={"data": [
            {"name": n, "enabled": n in self.tools} for n in ("web", "mobile_device", "terminal")]})

    def ready(self, need_hermes=True, on_wake=lambda: None):
        def wake(distro):
            self.wakes += 1
            on_wake()
        return ensure_ready(CONFIG, self.client, need_hermes, wake=wake, sleep=self.slept.append)

    def test_all_ready(self):
        self.assertTrue(all(c.ok for c in self.ready()))
        self.assertEqual(self.wakes, 0)

    def test_wakes_wsl_once_then_waits(self):
        self.up = False
        checks = self.ready(on_wake=lambda: setattr(self, "up", True))
        self.assertTrue(all(c.ok for c in checks))
        self.assertEqual(self.wakes, 1)

    def test_gives_up_after_30_seconds(self):
        self.up = False
        self.assertFalse(all(c.ok for c in self.ready()))
        self.assertEqual(self.wakes, 1)
        self.assertLessEqual(sum(self.slept), 30)

    def test_extra_hermes_tool_blocks_public_work(self):
        self.tools = ["web", "mobile_device"]
        bad = [c for c in self.ready() if not c.ok]
        self.assertEqual(len(bad), 1)
        self.assertIn("mobile_device", bad[0].detail)

    def test_missing_web_tool_blocks_public_work(self):
        self.tools = []
        self.assertFalse(all(c.ok for c in self.ready()))

    def test_private_work_does_not_contact_hermes(self):
        self.assertTrue(all(c.ok for c in self.ready(need_hermes=False)))
        self.assertNotIn(8642, self.ports)

    def test_doctor_checks_wrong_key_is_rejected(self):
        self.assertTrue(all(c.ok for c in doctor(CONFIG, self.client)))
        self.check_keys = False
        self.assertEqual(len([c for c in doctor(CONFIG, self.client) if not c.ok]), 2)

    def test_doctor_reports_servers_down(self):
        self.up = False
        self.assertFalse(any(c.ok for c in doctor(CONFIG, self.client)))
