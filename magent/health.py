"""에이전트 서버의 연결, 인증, 도구 제한 점검."""
import contextlib
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .config import AgentConfig, Config

WAIT_SECONDS = 30


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def wake_wsl(distro: str) -> None:
    try:
        subprocess.run(["wsl.exe", "-d", distro, "--exec", "true"], capture_output=True, timeout=30,
                       creationflags=subprocess.CREATE_NO_WINDOW)  # 창에서 부를 때 콘솔이 깜빡이지 않게
    except (OSError, subprocess.TimeoutExpired):
        pass


@contextlib.contextmanager
def keep_wsl(distro: str) -> Iterator[None]:
    """열린 터미널이 없으면 WSL은 약 15초 뒤 서버와 함께 꺼진다. 의뢰를 처리하는 동안 켜 둔다."""
    try:
        # cat은 입력이 닫히면 끝나므로, 이 프로그램이 갑자기 꺼져도 남지 않는다.
        holder = subprocess.Popen(["wsl.exe", "-d", distro, "--exec", "cat"], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        yield
        return
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            holder.stdin.close()
        try:
            holder.wait(5)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait()


def _alive(agent: AgentConfig, client: httpx.Client) -> bool:
    parts = urlsplit(agent.base_url)
    try:
        return client.get(f"{parts.scheme}://{parts.netloc}/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def _get(agent: AgentConfig, client: httpx.Client, path: str, key: str) -> httpx.Response | None:
    try:
        return client.get(agent.base_url + path, headers={"Authorization": f"Bearer {key}"}, timeout=15)
    except httpx.HTTPError:
        return None


def _alive_check(name: str, alive: bool) -> Check:
    hint = " Ollama와 게이트웨이를 확인하세요." if name == "OpenClaw" else ""
    return Check(f"{name} 연결", alive, "정상" if alive else f"{name} 서버가 응답하지 않습니다.{hint}")


def _tools_check(config: Config, client: httpx.Client) -> Check:
    name = "Hermes 도구 제한"
    response = _get(config.hermes, client, "/v1/toolsets", config.hermes.key)
    if response is None or response.status_code != 200:
        status = "연결 실패" if response is None else f"HTTP {response.status_code}"
        return Check(name, False, f"도구 목록을 확인할 수 없습니다({status}).")
    try:
        enabled = sorted(t["name"] for t in response.json()["data"] if t["enabled"])
    except (ValueError, KeyError, TypeError):
        return Check(name, False, "도구 목록 형식을 읽을 수 없습니다.")
    return Check(name, enabled == ["web"], "켜진 도구: " + (", ".join(enabled) or "없음"))


def ensure_ready(config: Config, client: httpx.Client, need_hermes: bool,
                 wake=wake_wsl, sleep=time.sleep) -> list[Check]:
    agents = {"OpenClaw": config.openclaw}
    if need_hermes:
        agents["Hermes"] = config.hermes
    alive = {name: _alive(agent, client) for name, agent in agents.items()}
    if not all(alive.values()):
        wake(config.distro)
        for _ in range(WAIT_SECONDS):
            alive = {name: ok or _alive(agents[name], client) for name, ok in alive.items()}
            if all(alive.values()):
                break
            sleep(1)
    checks = [_alive_check(name, ok) for name, ok in alive.items()]
    if alive.get("Hermes"):
        checks.append(_tools_check(config, client))
    return checks


def doctor(config: Config, client: httpx.Client) -> list[Check]:
    checks = []
    for name, agent, path in (("OpenClaw", config.openclaw, "/v1/models"),
                              ("Hermes", config.hermes, "/v1/toolsets")):
        checks.append(_alive_check(name, _alive(agent, client)))
        good, bad = _get(agent, client, path, agent.key), _get(agent, client, path, "wrong-key")
        ok = good is not None and good.status_code == 200 and bad is not None and bad.status_code == 401
        checks.append(Check(f"{name} 인증", ok, "정상" if ok else
                            "올바른 키가 거부되거나 틀린 키가 허용됐습니다." if good is not None else "연결할 수 없습니다."))
    checks.append(_tools_check(config, client))
    return checks
