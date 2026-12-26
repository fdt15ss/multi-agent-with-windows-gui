"""두 에이전트의 OpenAI 호환 API 호출."""
import json
import time
from collections.abc import Callable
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


OnTool = Callable[[str, str], None]  # 도구 이름, 검색어나 주소


class _Agent:
    name = ""
    stream = False
    options: dict = {}

    def __init__(self, config: AgentConfig, client: httpx.Client):
        self.config = config
        self.client = client

    def _read(self, response: httpx.Response, deadline: float, on_tool: OnTool | None) -> tuple[str, str | None]:
        """(답, 끝난 이유)를 반환한다."""
        choice = json.loads(response.read())["choices"][0]
        return choice["message"]["content"], choice.get("finish_reason")

    def run(self, prompt: str, web: bool, timeout: int, on_tool: OnTool | None = None) -> AgentResult:
        started = time.monotonic()

        def failed(error, retryable=False):
            return AgentResult(False, "", f"{self.name} {error}", time.monotonic() - started, retryable)

        try:
            with self.client.stream(
                "POST", self.config.base_url + "/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.config.key}"},
                json={"model": self.config.model, "stream": self.stream,
                      "messages": [{"role": "user", "content": prompt}], **self.options},
                timeout=httpx.Timeout(timeout, connect=10),
            ) as response:
                # 서버의 오류 본문에는 키나 프롬프트가 섞일 수 있어 상태 코드만 남긴다.
                code = response.status_code
                if code == 401:
                    return failed("API 키가 거부됐습니다. `magent doctor`로 점검하세요.")
                if code != 200:
                    return failed(f"서버 오류(HTTP {code})", code == 429 or code >= 500)
                text, finish = self._read(response, started + timeout, on_tool)
                # 짝이 맞지 않는 서로게이트는 저장이나 출력에서 오류를 내므로 바꾼다.
                text = text.strip().encode("utf-8", "replace").decode("utf-8")
        except httpx.TimeoutException:
            return failed(f"응답 시간 초과({timeout}초)", True)
        except httpx.HTTPError as e:
            return failed(f"연결 실패({type(e).__name__})", True)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return failed("응답 형식을 읽을 수 없습니다")
        if finish == "length":
            return failed("응답이 길이 제한으로 중간에 잘렸습니다")
        if finish == "error":
            return failed("처리 중 오류가 났습니다", True)
        if not text:
            return failed("응답이 비어 있습니다", True)
        return AgentResult(True, text, "", time.monotonic() - started)


class HermesAgent(_Agent):
    """어떤 검색을 하고 어떤 페이지를 여는지 볼 수 있도록 답을 조금씩 나눠 받는다."""
    name = "hermes"
    stream = True

    def _read(self, response, deadline, on_tool):
        text, finish, event = "", None, ""
        for line in response.iter_lines():
            if time.monotonic() > deadline:
                raise httpx.ReadTimeout("전체 시간 초과")
            field, _, value = line.partition(":")
            value = value.strip()
            if not line:
                event = ""
            elif field == "event":
                event = value
            elif field == "data" and value == "[DONE]":
                break
            elif field == "data":
                data = json.loads(value)
                if event == "hermes.tool.progress":
                    if data.get("status") == "running":
                        text = ""  # 도구를 쓰기 전에 한 말은 최종 답이 아니다
                        if on_tool:
                            on_tool(str(data.get("tool", "")), str(data.get("label") or ""))
                    continue
                choice = data["choices"][0]
                text += choice["delta"].get("content") or ""
                finish = choice.get("finish_reason") or finish
        if finish is None:
            raise httpx.RemoteProtocolError("답이 끝나기 전에 연결이 끊겼습니다")
        return text, finish


class OpenClawAgent(_Agent):
    name = "openclaw"
    options = {"temperature": 0}  # 같은 의뢰에는 같은 판단을 하게 하고, 중국어가 섞이는 것을 줄인다

    def run(self, prompt: str, web: bool, timeout: int, on_tool: OnTool | None = None) -> AgentResult:
        if web:
            return AgentResult(False, "", "openclaw 서버에는 웹 도구가 없습니다", 0.0)
        return super().run(prompt, web, timeout, on_tool)
