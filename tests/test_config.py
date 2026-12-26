import tempfile
import unittest
from pathlib import Path

from magent.config import AgentConfig, Config, ConfigError, load_config, save_config


def sample(url="http://127.0.0.1:8642/p/magent"):
    return Config(
        hermes=AgentConfig(url, "hermes-agent", "secret-key-h"),
        openclaw=AgentConfig("http://127.0.0.1:19789", "openclaw", "secret-key-o"),
    )


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sub" / "config.json"

    def test_config_roundtrip(self):
        save_config(self.path, sample())
        self.assertEqual(load_config(self.path), sample())

    def test_key_is_hidden_in_repr(self):
        self.assertNotIn("secret-key", repr(sample()))

    def test_missing_config_names_setup_command(self):
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("scripts/setup_agents.py", str(caught.exception))

    def test_incomplete_config_names_setup_command(self):
        self.path.parent.mkdir()
        self.path.write_text('{"distro": "multi-agent"}', encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("scripts/setup_agents.py", str(caught.exception))

    def test_rejects_non_loopback_url(self):
        for url in ("http://192.168.0.2:8642", "https://example.com", "http://127.0.0.1.evil.com"):
            with self.subTest(url), self.assertRaises(ValueError):
                AgentConfig(url, "m", "k")
