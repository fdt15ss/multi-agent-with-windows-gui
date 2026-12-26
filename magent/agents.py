"""두 에이전트의 OpenAI 호환 API 호출."""
import time
from dataclasses import dataclass

import httpx

from .config import AgentConfig

HERMES_TIMEOUT = 180
OPENCLAW_TIMEOUT = 300


@dataclass(frozen=True)
class AgentResult:
    ok: bool
    text: str
    error: str
    seconds: float
    retryable: bool = False


def make_client() -> httpx.Client:
    return httpx.Client(trust_env=False, follow_redirects=False)


class _Agent:
    name = ""

    def __init__(self, config: AgentConfig, client: httpx.Client):
        self.config = config
        self.client = client

    def run(self, prompt: str, web: bool, timeout: int) -> AgentResult:
        started = time.monotonic()

        def failed(error, retryable=False):
            return AgentResult(False, "", error, time.monotonic() - started, retryable)

        try:
            response = self.client.post(
                self.config.base_url + "/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.config.key}"},
                json={"model": self.config.model, "stream": False,
                      "messages": [{"role": "user", "content": prompt}]},
                timeout=httpx.Timeout(timeout, connect=10),
            )
        except httpx.TimeoutException:
            return failed(f"{self.name} 응답 시간 초과({timeout}초)", True)
        except httpx.HTTPError as e:
            return failed(f"{self.name} 연결 실패({type(e).__name__})", True)
        # 서버의 오류 본문에는 키나 프롬프트가 섞일 수 있어 상태 코드만 남긴다.
        if response.status_code == 401:
            return failed(f"{self.name} API 키가 거부됐습니다. `magent doctor`로 점검하세요.")
        if response.status_code != 200:
            code = response.status_code
            return failed(f"{self.name} 서버 오류(HTTP {code})", code == 429 or code >= 500)
        try:
            choice = response.json()["choices"][0]
            # 짝이 맞지 않는 서로게이트는 저장이나 출력에서 오류를 내므로 바꾼다.
            text = choice["message"]["content"].strip().encode("utf-8", "replace").decode("utf-8")
            cut = choice.get("finish_reason") == "length"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return failed(f"{self.name} 응답 형식을 읽을 수 없습니다")
        if cut:
            return failed(f"{self.name} 응답이 길이 제한으로 중간에 잘렸습니다")
        if not text:
            return failed(f"{self.name} 응답이 비어 있습니다", True)
        return AgentResult(True, text, "", time.monotonic() - started)


class HermesAgent(_Agent):
    name = "hermes"


class OpenClawAgent(_Agent):
    name = "openclaw"

    def run(self, prompt: str, web: bool, timeout: int) -> AgentResult:
        if web:
            return AgentResult(False, "", "openclaw 서버에는 웹 도구가 없습니다", 0.0)
        return super().run(prompt, web, timeout)
