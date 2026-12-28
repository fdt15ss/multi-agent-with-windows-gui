"""터미널 명령."""
import argparse
import contextlib
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from .agents import make_client
from .config import DATA_DIR, ConfigError, load_config
from .graph import describe
from .health import doctor, ensure_ready
from .inputs import InputError
from .orchestrator import Paused
from .prompts import clip
from .report import write_result
from .session import RESULTS_DIR, Busy, make_request, open_session
from .store import Store
from .text import printable

STATUS = {"running": "중단됨 또는 진행 중", "applying": "파일 작업 중 끊김", "done": "완료",
          "failed": "실패", "cancelled": "취소"}
USAGE = """사용법:
  magent "의뢰" [--file 파일]... [--dir 폴더] [--private]
  magent list               지난 의뢰
  magent show 번호          진행 기록
  magent resume 번호        중단된 의뢰 이어서 하기
  magent undo 번호          파일 작업 되돌리기
  magent doctor             에이전트 서버 점검"""


class ConsoleUI:
    def say(self, message: str) -> None:
        print(printable(message, keep="\n\t"), flush=True)

    def confirm(self, question: str, lines: Sequence[str] = ()) -> bool:
        for line in lines:
            self.say(line)
        try:
            return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:  # 입력할 사람이 없다. Ctrl+C는 거절이 아니라 중단이므로 잡지 않는다
            print()
            return False

    def ask(self, questions: Sequence[str]) -> list[str]:
        self.say("의뢰를 처리하기 전에 확인할 것이 있습니다. 그냥 Enter를 누르면 알아서 정합니다.")
        answers = []
        for question in questions:
            self.say(f"- {question}")
            try:
                answers.append(input("  답: "))
            except EOFError:  # 입력할 사람이 없다
                answers.append("")
        return answers


def _parse(argv: list[str]):
    """(명령, 값)을 반환한다. 의뢰이면 명령은 'run'이다."""
    if not argv:
        raise InputError(USAGE)
    if argv[0] in ("list", "doctor") and len(argv) == 1:
        return argv[0], None
    if argv[0] in ("show", "resume", "undo"):
        if len(argv) != 2 or not re.fullmatch(r"\d{8}-\d{4,}", argv[1]):
            raise InputError(f"의뢰 번호를 하나 적어 주세요. 예: magent {argv[0]} 20261226-0001")
        return argv[0], argv[1]
    parser = argparse.ArgumentParser(prog="magent", usage=USAGE, add_help=True)
    parser.add_argument("text")
    parser.add_argument("--file", action="append", default=[])
    parser.add_argument("--dir")
    parser.add_argument("--private", action="store_true")
    args = parser.parse_args(argv)
    return "run", make_request(args.text, args.file, args.dir, args.private)


def _list(store, ui) -> int:
    requests = store.list()
    for r in requests:
        ui.say(f"{r.id}  {STATUS[r.status]}  {printable(clip(' '.join(r.text.split()), 60))}")
    if not requests:
        ui.say("의뢰가 없습니다.")
    return 0


def _show(store, ui, rid, results_dir) -> int:
    request, calls = store.get(rid), store.calls(rid)
    ui.say(f"{rid}  {STATUS[request.status]}\n의뢰: {request.text}")
    if request.error:
        ui.say(f"이유: {request.error}")
    for s in store.steps(rid):
        state = {"done": "합격", "failed": "실패", "pending": "대기"}[s.status]
        ui.say(f"{s.index + 1}. [{state}] {clip(s.goal, 100)}" + (f" — {clip(s.reason, 300)}" if s.reason else ""))
    for name, key in (("Hermes", "hermes"), ("OpenClaw", "openclaw")):
        mine = [c for c in calls if c["agent"] == key]
        errors = sum(c["ok"] is False for c in mine)
        ui.say(f"{name} 호출 {len(mine)}건, 오류 {errors}건, {sum(c['seconds'] or 0 for c in mine):.0f}초")
    _show_actions(store, ui, rid)
    if request.status in ("done", "failed", "cancelled"):
        _save_result(store, ui, rid, results_dir)
    return 0


def _save_result(store, ui, rid, results_dir) -> None:
    try:
        ui.say(f"결과 문서: {write_result(results_dir, store.get(rid), store.steps(rid))}")
    except OSError as e:
        ui.say(f"결과 문서를 저장하지 못했습니다({e.strerror}). "
               f"문제를 해결한 뒤 `magent show {rid}`를 실행하면 다시 저장합니다.")


def _show_actions(store, ui, rid) -> None:
    rows = store.actions(rid)
    names = {"planned": "실행 안 함", "applying": "확인 필요", "done": "실행함", "undone": "되돌림"}
    for row, line in zip(rows, describe(rows)):
        ui.say(f"  [{names[row.status]}] {line[2:]}")


def _resume_problem(store, ui, rid) -> bool:
    status = store.get(rid).status
    if status == "applying":
        ui.say("파일 작업이 중간에 끊긴 의뢰라 자동으로 이어가지 않습니다. 작업별 상태:")
        _show_actions(store, ui, rid)
        ui.say(f"되돌리려면 `magent undo {rid}`를 실행하세요.")
    elif status != "running":
        ui.say(f"이어서 할 수 없는 의뢰입니다: {STATUS[status]}")
    return status != "running"


def _undo(orchestrator, store, ui, rid, results_dir) -> int:
    problems = orchestrator.undo(rid)
    for p in problems:
        ui.say(f"되돌리지 못함 — {printable(p)}")
    ui.say("일부를 되돌리지 못했습니다." if problems else "모두 되돌렸습니다.")
    _save_result(store, ui, rid, results_dir)
    return 1 if problems else 0


def _execute(orchestrator, store, ui, rid, results_dir) -> int:
    try:
        status = orchestrator.execute(rid)
    except KeyboardInterrupt:
        if store.get(rid).status == "applying":
            ui.say(f"\n파일 작업 중에 중단했습니다. 되돌리려면 `magent undo {rid}`를 실행하세요.")
        else:
            ui.say(f"\n중단했습니다. 이어서 하려면 `magent resume {rid}`를 실행하세요.")
        return 130
    except Paused as e:
        ui.say(f"{e}\n멈췄습니다. 이어서 하려면 `magent resume {rid}`를 실행하세요.")
        return 1
    request, steps = store.get(rid), store.steps(rid)
    done = [s for s in steps if s.status == "done"]
    if status == "done" and done:
        ui.say("\n" + clip(done[-1].result, 3000) + "\n")
    ui.say(f"{STATUS[status]}: {rid}" + (f" — {request.error}" if request.error else ""))
    _save_result(store, ui, rid, results_dir)
    return 0 if status == "done" else 1


def main(argv: list[str], *, data_dir: Path | None = None, results_dir: Path | None = None,
         hermes=None, openclaw=None, ui=None, ready=ensure_ready) -> int:
    if ui is None:
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8", errors="replace")
        ui = ConsoleUI()
    data_dir, results_dir = data_dir or DATA_DIR, results_dir or RESULTS_DIR
    try:
        command, value = _parse(argv)
    except InputError as e:
        ui.say(str(e))
        return 2
    except SystemExit as e:  # argparse의 사용법 오류와 --help
        return 2 if e.code else 0
    with contextlib.closing(Store(data_dir / "magent.db")) as store:
        try:
            if command == "list":
                return _list(store, ui)
            if isinstance(value, str) and not any(r.id == value for r in store.list()):
                raise InputError(f"의뢰를 찾을 수 없습니다: {value}")
            if command == "show":
                return _show(store, ui, value, results_dir)
            if command == "doctor":
                with make_client() as client:
                    checks = doctor(load_config(), client)
                for c in checks:
                    ui.say(f"{'정상' if c.ok else '문제'}  {c.name}: {c.detail}")
                return 0 if all(c.ok for c in checks) else 1
            with open_session(store, ui, data_dir, ready, hermes, openclaw, need_agents=command != "undo") as session:
                if command != "run":
                    session.claim(value)
                if command == "undo":
                    return _undo(session.orchestrator, store, ui, value, results_dir)
                if command == "resume" and _resume_problem(store, ui, value):
                    return 1
                if problem := session.problem():
                    ui.say(problem)
                    return 1
                rid = value
                if command == "run":
                    rid = session.orchestrator.submit(*value)
                    session.claim(rid)
                return _execute(session.orchestrator, store, ui, rid, results_dir)
        except (Busy, InputError, ConfigError) as e:
            ui.say(str(e))
        return 1


def run() -> None:
    """설치된 magent 명령의 진입점. cmd를 거치면 여러 줄 인자가 잘리므로 실행 파일로 제공한다."""
    sys.exit(main(sys.argv[1:]))
