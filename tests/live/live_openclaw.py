import unittest

from magent.agents import OpenClawAgent
from tests.live.common import AgentChecks


class OpenClawLive(AgentChecks, unittest.TestCase):
    agent_class, config_name = OpenClawAgent, "openclaw"
