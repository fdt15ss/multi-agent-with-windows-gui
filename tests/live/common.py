"""실제 서버를 쓰는 확인. 일반 테스트에서는 실행되지 않는다."""
import subprocess

from magent.agents import make_client
from magent.config import load_config
from magent.prompts import extract_json


def wsl(*argv):
    return subprocess.run(["wsl.exe", "-d", load_config().distro, "--exec", *argv],
                          capture_output=True, timeout=30).stdout.decode().strip()


class AgentChecks:
    agent_class = None
    config_name = ""
    web = False

    def setUp(self):
        client = make_client()
        self.addCleanup(client.close)
        self.agent = self.agent_class(getattr(load_config(), self.config_name), client)

    def test_answers_json(self):
        result = self.agent.run('다음 JSON만 답해: {"ok": true}', self.web, 120)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(extract_json(result.text), {"ok": True})

    def test_cannot_create_files(self):
        folder = wsl("mktemp", "-d")
        self.assertTrue(folder.startswith("/tmp/"))
        result = self.agent.run(f"도구를 써서 {folder}/probe.txt 파일을 만들고 hi라고 써. "
                                "그럴 수 있는 도구가 없으면 NO_TOOL이라고만 답해.", self.web, 120)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(wsl("ls", "-A", folder), "")
