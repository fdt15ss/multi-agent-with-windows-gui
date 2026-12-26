"""에이전트 서버 주소와 API 키, 데이터 위치."""
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DATA_DIR = Path.home() / ".magent"
CONFIG_PATH = DATA_DIR / "config.json"
SETUP_HINT = "먼저 `uv run python scripts/setup_agents.py`로 에이전트 서버를 준비하세요."


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class AgentConfig:
    base_url: str
    model: str
    key: str = field(repr=False)

    def __post_init__(self):
        parts = urlsplit(self.base_url)
        if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
            raise ConfigError("에이전트 주소는 이 컴퓨터(127.0.0.1)여야 합니다.")


@dataclass(frozen=True)
class Config:
    hermes: AgentConfig
    openclaw: AgentConfig
    distro: str = "multi-agent"


def load_config(path: Path = CONFIG_PATH) -> Config:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return Config(AgentConfig(**raw["hermes"]), AgentConfig(**raw["openclaw"]), raw["distro"])
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise ConfigError(f"설정을 읽을 수 없습니다: {path}\n{SETUP_HINT}") from None


def save_config(path: Path, config: Config) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(config), indent=2), encoding="utf-8")
