"""Windows에서 실행: 두 에이전트의 magent 전용 API 서버를 준비한다.

    uv run python scripts/setup_agents.py openclaw
    uv run python scripts/setup_agents.py hermes            # 평소 Hermes를 백업하고 재시작한다
    uv run python scripts/setup_agents.py rollback-hermes   # 백업으로 되돌린다
"""
import json
import secrets
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from magent.config import CONFIG_PATH  # noqa: E402

DISTRO = "multi-agent"
SERVERS = {
    "openclaw": ("http://127.0.0.1:19789", "openclaw"),
    "hermes": ("http://127.0.0.1:8642/p/magent", "hermes-agent"),
}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in (*SERVERS, "rollback-hermes"):
        print(__doc__)
        return 2
    action = sys.argv[1]
    code = Path(__file__).with_name("wsl_agent_setup.py").read_text(encoding="utf-8")
    keys = {name: secrets.token_hex(32) for name in ("openclaw", "hermes", "hermes_default")}
    done = subprocess.run(["wsl.exe", "-d", DISTRO, "--exec", "python3", "-c", code, action],
                          input=json.dumps(keys).encode())
    if done.returncode and action == "hermes":
        print("준비가 중간에 멈췄습니다. 백업했다는 안내가 나왔다면 rollback-hermes를 실행해 되돌리세요.")
    if done.returncode or action not in SERVERS:
        return done.returncode
    raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {"distro": DISTRO}
    url, model = SERVERS[action]
    raw[action] = {"base_url": url, "model": model, "key": keys[action]}
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    print(f"{action} 주소와 키를 {CONFIG_PATH}에 저장했습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
