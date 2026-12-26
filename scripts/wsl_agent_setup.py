"""WSL 안에서 실행된다. 키는 표준 입력(JSON)으로만 받는다. setup_agents.py가 호출한다."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
os.environ["PATH"] = f"{HOME}/.local/bin:{HOME}/.npm-global/bin:" + os.environ["PATH"]
HERMES = HOME / ".hermes"
MODEL = "qwen4"  # Ollama에 설치된 모델 이름
PROFILE = HERMES / "profiles" / "magent"
PROFILE_CONFIG = """\
model:
  default: "upstage/solar-mini-4-5:free"
  provider: "nous"
  base_url: "https://inference-api.nousresearch.com/v1"
platform_toolsets:
  api_server: [web]
agent:
  disabled_toolsets: [mobile_device]
memory:
  memory_enabled: false
  user_profile_enabled: false
"""


def run(*argv, check=True):
    done = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=150)
    if check and done.returncode:
        sys.exit(f"{' '.join(argv[:4])} 실패 ({done.returncode}): {(done.stderr or done.stdout)[-600:]}")
    return done.stdout


def write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o600)


def openclaw(keys):
    state = HOME / ".openclaw-magent"
    if state.exists():
        sys.exit(f"{state}가 이미 있어 멈춥니다.")
    models = json.loads(run("openclaw", "config", "get", "models", "--json"))
    # 목록에 없는 모델은 읽을 길이를 알 수 없어 긴 첨부가 잘릴 수 있으므로 직접 등록한다.
    known = models["providers"]["ollama"]["models"]
    models["providers"]["ollama"]["apiKey"] = "ollama-local"  # 읽어 온 값은 가려져 있고, 로컬 Ollama에는 키가 필요 없다
    if all(m["id"] != MODEL for m in known):
        known.insert(0, {"id": MODEL, "name": MODEL, "api": "ollama", "reasoning": True, "input": ["text"],
                         "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                         "contextWindow": 32768, "contextTokens": 32768, "maxTokens": 16384})
    state.mkdir(mode=0o700)
    write_private(state / "openclaw.json", json.dumps({
        "models": models,
        "agents": {"defaults": {
            "model": {"primary": f"ollama/{MODEL}"},
            "workspace": str(HOME / ".openclaw" / "workspace-magent"),
            "skipBootstrap": True,
            "thinkingDefault": "off",  # 켜 두면 짧은 판단에도 가끔 1분 넘게 걸린다
        }},
        "tools": {"deny": ["*"]},
        "gateway": {
            "mode": "local", "port": 19789, "bind": "loopback",
            "auth": {"mode": "token", "token": keys["openclaw"]},
            "http": {"endpoints": {"chatCompletions": {"enabled": True}}},
        },
    }, indent=2))
    print(run("openclaw", "--profile", "magent", "gateway", "install", "--port", "19789")[-600:])


def hermes(keys):
    if PROFILE.exists():
        sys.exit(f"{PROFILE}가 이미 있어 멈춥니다.")
    config, env = HERMES / "config.yaml", HERMES / ".env"
    config_text, env_text = config.read_text(encoding="utf-8"), env.read_text(encoding="utf-8")
    marker = "\nplatform_toolsets:\n"
    if config_text.count(marker) != 1 or "\n  api_server:" in config_text or "\nAPI_SERVER_" in "\n" + env_text:
        sys.exit("기존 Hermes 설정이 예상과 달라 아무것도 바꾸지 않았습니다.")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for path in (config, env):
        shutil.copy2(path, f"{path}.before-magent-{stamp}")
    print(f"백업: {config}.before-magent-{stamp}, {env}.before-magent-{stamp}")
    # 기본 프로필의 API 설정이 복사되지 않도록 프로필을 먼저 만든다.
    run("hermes", "profile", "create", "magent", "--no-skills", "--no-alias")
    write_private(PROFILE / "config.yaml", PROFILE_CONFIG)
    profile_env = PROFILE / ".env"
    old = profile_env.read_text(encoding="utf-8") if profile_env.exists() else ""
    write_private(profile_env, old.rstrip("\n") + f"\nAPI_SERVER_KEY={keys['hermes']}\n")
    # 도구 제한을 먼저 쓴다. 반대 순서로 중간에 멈추면 평소 도구가 API로 열릴 수 있다.
    write_private(config, config_text.replace(marker, marker + "  api_server: [web]\n"))
    write_private(env, env_text.rstrip("\n") + "\n\n# magent\nAPI_SERVER_ENABLED=true\nAPI_SERVER_HOST=127.0.0.1\n"
                  f"API_SERVER_PORT=8642\nAPI_SERVER_KEY={keys['hermes_default']}\n")
    print(run("hermes", "-p", "default", "gateway", "restart")[-600:])


def rollback_hermes(_keys):
    """가장 최근 백업으로 되돌리고 magent 프로필을 지운다."""
    for name in ("config.yaml", ".env"):
        backups = sorted(HERMES.glob(f"{name}.before-magent-*"))
        if not backups:
            sys.exit(f"{name} 백업이 없습니다.")
        shutil.copy2(HERMES / name, HERMES / f"{name}.before-rollback-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(backups[-1], HERMES / name)
    if PROFILE.exists():
        run("hermes", "profile", "delete", "magent", "-y")
    print(run("hermes", "-p", "default", "gateway", "restart")[-600:])


{"openclaw": openclaw, "hermes": hermes, "rollback-hermes": rollback_hermes}[sys.argv[1]](json.load(sys.stdin))
