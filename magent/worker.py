"""창이 멈추지 않도록 의뢰를 다른 스레드에서 처리한다."""
import contextlib
import queue
import threading
import time
import traceback
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .config import ConfigError
from .inputs import InputError
from .orchestrator import Paused
from .report import write_result
from .session import Busy, open_session
from .store import Store


class Worker(QObject):
    """신호는 창의 스레드에서 처리된다. 한 번에 작업 하나만 한다."""
    started = Signal(str)  # 의뢰 번호. 이때부터 의뢰가 기록에 있다
    said = Signal(str)
    asked = Signal(str, list)  # 받는 쪽은 반드시 answer를 불러야 한다
    questioned = Signal(list)  # 받는 쪽은 반드시 answer를 불러야 한다
    finished = Signal(str)  # 안내할 문제. 없으면 빈 문자열

    def __init__(self, data_dir: Path, results_dir: Path, hermes, openclaw, ready):
        super().__init__()
        self.data_dir, self.results_dir, self.ready = data_dir, results_dir, ready
        self.hermes, self.openclaw = hermes, openclaw
        self.busy = False
        self.request_id = None
        self.touching_files = False  # 참이면 끝나기 전에 프로그램을 종료하면 안 된다
        self.stopping = threading.Event()
        self._answers = queue.SimpleQueue()
        self._thread = None
        self.finished.connect(self._idle)

    def start(self, kind: str, value) -> None:
        """kind는 run(본문, 옵션), resume(번호), undo(번호)."""
        self.busy, self.request_id = True, None
        self.stopping.clear()
        self.touching_files = kind == "undo"
        self._thread = threading.Thread(target=self._run, args=(kind, value), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stopping.set()

    def answer(self, value: bool | list[str]) -> None:
        self._answers.put(value)

    def wait_for_files(self) -> None:
        while self.touching_files and self._thread.is_alive():
            time.sleep(0.02)

    def join(self, timeout: float) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _idle(self, _problem) -> None:
        self.busy = False

    # 아래는 작업 스레드에서 실행된다 ------------------------------------------

    def say(self, message: str) -> None:
        self.said.emit(message)

    def confirm(self, question: str, lines: Sequence[str] = ()) -> bool:
        self._check_stop()
        self.asked.emit(question, list(lines))
        yes = bool(self._answers.get())
        self._check_stop()  # 질문 중에 중단했으면 거절이 아니라 중단이다
        self.touching_files = yes and bool(lines)
        return yes

    def ask(self, questions: Sequence[str]) -> list[str]:
        self._check_stop()
        self.questioned.emit(list(questions))
        answers = self._answers.get()
        self._check_stop()
        return answers

    def _check_stop(self) -> None:
        self.touching_files = False
        if self.stopping.is_set():
            raise KeyboardInterrupt

    def _run(self, kind, value) -> None:
        try:
            problem = self._work(kind, value)
        except KeyboardInterrupt:
            problem = "중단했습니다. [이어서 하기]를 누르면 멈춘 곳부터 계속합니다."
        except Paused as e:
            problem = f"{e} [이어서 하기]를 누르면 멈춘 곳부터 계속합니다."
        except (Busy, InputError, ConfigError) as e:
            problem = str(e)
        except Exception as e:
            problem = f"예상하지 못한 오류가 났습니다({type(e).__name__}). 자세한 내용: {self.data_dir / 'gui.log'}"
            with contextlib.suppress(OSError), (self.data_dir / "gui.log").open("a", encoding="utf-8") as f:
                f.write(time.strftime("\n%Y-%m-%d %H:%M:%S\n") + traceback.format_exc())
        self.touching_files = False
        self.finished.emit(problem)

    def _work(self, kind, value) -> str:
        with (contextlib.closing(Store(self.data_dir / "magent.db")) as store,
              open_session(store, self, self.data_dir, self.ready, self.hermes, self.openclaw,
                           need_agents=kind != "undo", before_call=self._check_stop) as session):
            if kind == "undo":
                rid = value
                session.claim(rid)
                self._begin(rid)
                problems = session.orchestrator.undo(rid)
                note = "되돌리지 못한 항목이 있습니다: " + " / ".join(problems) if problems else ""
            else:
                if problem := session.problem():
                    return problem
                self._check_stop()
                rid = value if kind == "resume" else session.orchestrator.submit(*value)
                session.claim(rid)
                self._begin(rid)
                session.orchestrator.execute(rid)
                note = ""
            try:
                write_result(self.results_dir, store.get(rid), store.steps(rid))
            except OSError as e:
                note = f"{note} 결과 파일을 저장하지 못했습니다({e.strerror}).".strip()
            return note

    def _begin(self, rid: str) -> None:
        self.request_id = rid
        self.started.emit(rid)
