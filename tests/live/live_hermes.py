import unittest

from magent.agents import HermesAgent, make_client
from magent.config import load_config
from magent.health import doctor
from magent.sources import fetch_text
from tests.live.common import AgentChecks


class HermesLive(AgentChecks, unittest.TestCase):
    agent_class, config_name, web = HermesAgent, "hermes", True

    def test_doctor_passes(self):
        with make_client() as client:
            self.assertEqual([c for c in doctor(load_config(), client) if not c.ok], [])

    def test_real_page_can_be_read(self):
        page = fetch_text("https://example.com/")
        self.assertTrue(page.ok, page.error)
        self.assertIn("Example Domain", page.text)
