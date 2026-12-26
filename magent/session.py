"""터미널과 창이 함께 쓰는 부분: 의뢰 검사, 동시 실행 방지, 오케스트레이터 준비."""
import contextlib
import msvcrt
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from .agents import HermesAgent, OpenClawAgent, make_client
from .config import load_config
from .inputs import InputError, read_attachment
from .orchestrator import UI, Orchestrator
from .store import Options, Store

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"
MAX_REQUEST = 8000


class Busy(Exception):
    pass


def make_request(text: str, files: Iterable[str], folder: str | None, private: bool) -> tuple[str, Options]:
    """에이전트를 부르기 전에 의뢰를 검사한다. 쓸 수 없으면 InputError."""
    text = text.strip()
    if not text:
        raise InputError("의뢰 내용이 비어 있습니다.")
    if len(text) > MAX_REQUEST:
        raise InputError(f"의뢰는 {MAX_REQUEST:,}자까지 쓸 수 있습니다. 긴 내용은 파일로 첨부하세요.")
    paths = [Path(f).absolute() for f in files]
    for path in paths:
        read_attachment(path)
    if folder is not None and not folder.strip():
        raise InputError("폴더 경로가 비어 있습니다.")
    root = Path(folder).resolve() if folder else None
    if root and not root.is_dir():
        raise InputError(f"폴더를 찾을 수 없습니다: {root}")
    return text, Options(private, tuple(map(str, paths)), str(root) if root else None)


@contextlib.contextmanager
def _lock(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "magent.lock").open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Busy("다른 magent가 의뢰를 처리하고 있습니다. 끝난 뒤 다시 시도하세요.") from None
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


@dataclass
class Session:
    orchestrator: Orchestrator
    problem: Callable[[], str]  # 의뢰를 시작할 수 없는 이유. 없으면 빈 문자열


@contextlib.contextmanager
def open_session(store: Store, ui: UI, data_dir: Path, ready, hermes=None, openclaw=None, *,
                 need_agents: bool = True, wrap=lambda agent: agent) -> Iterator[Session]:
    """한 번에 하나만 열린다. 이미 열려 있으면 Busy."""
    with (_lock(data_dir), make_client() as client,
          contextlib.closing(sqlite3.connect(data_dir / "checkpoints.db", check_same_thread=False)) as db):
        config = None
        if hermes is None and need_agents:
            config = load_config()
            hermes, openclaw = HermesAgent(config.hermes, client), OpenClawAgent(config.openclaw, client)

        def problem(need_hermes: bool = False) -> str:
            return " ".join(f"{c.name}: {c.detail}" for c in ready(config, client, need_hermes) if not c.ok)

        yield Session(Orchestrator(store, wrap(hermes), wrap(openclaw), ui, SqliteSaver(db),
                                   check_hermes=lambda: problem(True), trash_dir=data_dir / "trash"), problem)
