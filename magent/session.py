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
from .health import keep_wsl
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
                 need_agents: bool = True, before_call: Callable[[], None] = lambda: None) -> Iterator[Session]:
    """한 번에 하나만 열린다. 이미 열려 있으면 Busy."""
    with (_lock(data_dir), make_client() as client,
          contextlib.closing(sqlite3.connect(data_dir / "checkpoints.db", check_same_thread=False)) as db,
          contextlib.ExitStack() as held):
        config = None
        if hermes is None and need_agents:
            config = load_config()
            held.enter_context(keep_wsl(config.distro))
            hermes, openclaw = HermesAgent(config.hermes, client), OpenClawAgent(config.openclaw, client)

        def problem(need_hermes: bool = False) -> str:
            return " ".join(f"{c.name}: {c.detail}" for c in ready(config, client, need_hermes) if not c.ok)

        yield Session(Orchestrator(store, hermes, openclaw, ui, SqliteSaver(db),
                                   check_hermes=lambda: problem(True), trash_dir=data_dir / "trash",
                                   before_call=before_call), problem)


def delete_requests(store: Store, rids: Iterable[str], data_dir: Path, results_dir: Path,
                    discard: Callable[[Path], bool]) -> None:
    """의뢰의 기록을 모두 지운다. 결과 파일과 되돌릴 때 보관한 파일은 discard로 휴지통에 보낸다.

    번호는 다시 쓰일 수 있다. 새 의뢰가 옛 진행 위치를 이어받지 않도록 의뢰 기록을 맨 마지막에 지운다.
    """
    with (_lock(data_dir),
          contextlib.closing(sqlite3.connect(data_dir / "checkpoints.db", check_same_thread=False)) as db):
        saver = SqliteSaver(db)
        for rid in rids:
            for folder in (results_dir / rid, data_dir / "trash" / rid):
                if folder.exists() and not discard(folder):
                    raise InputError(f"휴지통으로 보내지 못해 의뢰를 지우지 않았습니다. 열려 있는 파일이 있으면 닫고 "
                                     f"다시 시도하세요: {folder}")
            saver.delete_thread(rid)
            store.delete(rid)
