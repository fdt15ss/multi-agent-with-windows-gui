"""의뢰 시작과 재개, 질문 전달, 에이전트 호출과 기록."""
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from langsmith import tracing_context

from . import actions, prompts
from .agents import HERMES_TIMEOUT, OPENCLAW_TIMEOUT
from .config import DATA_DIR
from .graph import build_graph
from .inputs import CHUNK, InputError, list_entries, read_attachment, split_text
from .prompts import FormatError, clip
from .sources import fetch_text
from .store import Options, Request, Step, Store

CONTEXT_LIMIT = 12000
PREVIOUS_LIMIT = 6000
REVIEW_RESULT_LIMIT = 5000
REVIEW_CONTEXT_LIMIT = 7000
BATCH = 40


class UI(Protocol):
    def say(self, message: str) -> None: ...
    def confirm(self, question: str) -> bool: ...


class AgentUnavailable(Exception):
    pass


class StepFailed(Exception):
    pass


class Orchestrator:
    def __init__(self, store: Store, hermes, openclaw, ui: UI, checkpointer=None,
                 check_hermes: Callable[[], str | None] = lambda: None, fetch=fetch_text,
                 trash_dir: Path = DATA_DIR / "trash", sleep=time.sleep):
        self.store = store
        self.hermes = hermes
        self.openclaw = openclaw
        self.ui = ui
        self.sleep = sleep
        self.fetch = fetch
        self.trash_dir = trash_dir
        self.check_hermes = check_hermes
        self._hermes_checked = False
        self.graph = build_graph(self, checkpointer or InMemorySaver())

    # 의뢰 ------------------------------------------------------------------

    def submit(self, text: str, options: Options) -> str:
        return self.store.create(text, options)

    def execute(self, request_id: str) -> str:
        """새 의뢰를 시작하거나 중단된 의뢰를 이어서 실행하고 최종 상태를 반환한다."""
        if self.store.get(request_id).status == "applying":
            return "applying"  # 파일 작업이 중간에 끊겼다. 자동으로 이어가지 않는다.
        config = {"configurable": {"thread_id": request_id}, "recursion_limit": 500}
        # 추적이 켜지면 비공개 의뢰가 외부로 나갈 수 있으므로 환경 변수와 상관없이 끈다.
        with tracing_context(enabled=False):
            state = self.graph.get_state(config)
            if state.values and not state.next:
                return self.store.get(request_id).status
            payload = None if state.next else {"request_id": request_id, "index": 0, "attempt": 0}
            while True:
                out = self.graph.invoke(payload, config, durability="sync")
                pending = (out or {}).get("__interrupt__")
                if not pending:
                    return self.store.get(request_id).status
                payload = Command(resume=self._answer(pending[0].value))

    def undo(self, request_id: str) -> list[str]:
        """파일 작업을 되돌리고, 되돌리지 못한 항목의 안내문을 반환한다."""
        request = self.store.get(request_id)
        rows = self.store.actions(request_id)
        if not any(r.status in ("done", "applying") for r in rows):
            raise InputError("되돌릴 파일 작업이 없습니다.")
        if not Path(request.options.dir).is_dir():
            raise InputError(f"폴더를 찾을 수 없습니다: {request.options.dir}")
        problems = actions.undo(Path(request.options.dir), rows, self.trash_dir / request_id,
                                lambda seq, **f: self.store.update_action(request_id, seq, **f))
        if request.status == "applying":
            self.store.update(request_id, status="failed", error="파일 작업이 중간에 끊겨 되돌렸습니다.")
        return problems

    def _answer(self, ask: dict) -> bool:
        for line in ask.get("lines", ()):
            self.ui.say(line)
        return self.ui.confirm(ask["question"])

    # 에이전트 호출 ----------------------------------------------------------

    def ask(self, request_id: str, step_index: int | None, agent, purpose: str, prompt: str, parser):
        """형식이 틀리면 한 번 다시 요청한다. 통신이 끝내 실패하면 AgentUnavailable."""
        error = ""
        for _ in range(2):
            note = error and f"\n\n이전 답의 형식이 틀렸다({error}). 지정한 형식을 정확히 지킨다."
            result = self._call(request_id, step_index, agent, purpose, prompt + note)
            try:
                value = parser(result.text)
            except FormatError as e:
                error = str(e)
                self._log(request_id, step_index, agent, purpose, result, f"형식 오류: {error}")
                continue
            self._log(request_id, step_index, agent, purpose, result, "")
            return value
        raise FormatError(f"{agent.name} 응답 형식 오류: {error}")

    def _call(self, request_id, step_index, agent, purpose, prompt):
        is_hermes = agent is self.hermes
        if is_hermes and not self._hermes_checked:
            problem = self.check_hermes()
            if problem:
                raise AgentUnavailable(f"Hermes를 안전하게 쓸 수 없습니다. {problem}")
            self._hermes_checked = True
        timeout = HERMES_TIMEOUT if is_hermes else OPENCLAW_TIMEOUT
        result = agent.run(prompt, is_hermes, timeout)
        if not result.ok and result.retryable and is_hermes:
            self._log(request_id, step_index, agent, purpose, result, result.error)
            self.ui.say(f"  {result.error}. 10초 뒤 다시 시도합니다.")
            self.sleep(10)
            result = agent.run(prompt, is_hermes, timeout)
        if not result.ok:
            self._log(request_id, step_index, agent, purpose, result, result.error)
            hint = "" if is_hermes else " Ollama와 OpenClaw가 실행 중인지 `magent doctor`로 확인하세요."
            raise AgentUnavailable(result.error + "." * (not result.error.endswith(".")) + hint)
        return result

    def _log(self, request_id, step_index, agent, purpose, result, error):
        self.store.log_call(request_id, step_index, agent.name, purpose, not error, result.seconds, error)

    # 노드가 쓰는 작업 --------------------------------------------------------

    def classify(self, request: Request) -> str:
        return self.ask(request.id, None, self.openclaw, "visibility",
                        prompts.visibility_prompt(request.text), prompts.parse_visibility)

    def load_context(self, request: Request) -> str:
        parts = []
        for name in request.options.files:
            path = Path(name)
            chunks = split_text(read_attachment(path), CHUNK)
            if len(chunks) > 1:
                self.ui.say(f"[첨부] {path.name}: {len(chunks)}개로 나눠 요약합니다.")
                chunks = [self.ask(request.id, None, self.openclaw, "summary",
                                   prompts.summary_prompt(c), prompts.parse_text) for c in chunks]
            parts.append(f"# {path.name}\n" + "\n\n".join(chunks))
        return "\n\n".join(parts)

    def make_plan(self, request_id: str) -> None:
        request = self.store.get(request_id)
        options, private = request.options, request.visibility == "private"
        try:
            plan = self.ask(request.id, None, self.openclaw, "plan",
                            prompts.plan_prompt(request.text, request.visibility, bool(options.dir)),
                            prompts.parse_plan)
            kind, steps = plan.kind, plan.steps
        except FormatError:
            kind, steps = "other", [Step(0, request.text, "files" if options.dir else "text")]
        wants_files = kind == "files" or any(s.mode == "files" for s in steps)
        if options.dir and wants_files:
            kind, steps = "files", [Step(0, request.text, "files")]
        elif wants_files:
            raise StepFailed("파일을 정리하려면 `--dir 폴더경로`로 작업할 폴더를 지정해 주세요.")
        elif private and (kind == "research" or any(s.mode == "research" for s in steps)):
            for step in steps:
                step.mode = "text"
            steps[0].data["notice"] = ("비공개 의뢰라 웹 조사를 하지 않았습니다. 웹 조사가 필요하면 "
                                       "개인정보를 뺀 별도 의뢰로 나눠 주세요.")
            self.ui.say(steps[0].data["notice"])
        elif kind == "research" and all(s.mode != "research" for s in steps):
            steps[0].mode = "research"
        self.store.save_steps(request_id, steps)
        self.store.update(request_id, kind=kind)

    def context_for(self, request: Request, index: int) -> str:
        """첨부와 이전 단계의 결과를 합쳐 CONTEXT_LIMIT 안으로 줄인다."""
        done = [s for s in self.store.steps(request.id) if s.index < index]
        previous = clip("\n\n".join(f"# 이전 단계: {clip(s.goal, 200)}\n{s.result}" for s in done), PREVIOUS_LIMIT)
        if any(s.mode == "research" for s in done):
            previous += "\n\n위 조사 결과 중 확인된 주장만 쓰고, 각 사실 뒤에 출처 URL을 그대로 유지한다."
        room = CONTEXT_LIMIT - len(previous) - 2
        return "\n\n".join(p for p in (clip(request.context or "", room), previous) if p)

    def propose(self, request: Request, step: Step, feedback: str) -> tuple[list, str]:
        """파일 작업을 묶음별로 제안받아 검수하고 합친다. (작업 목록, 문제)를 반환한다."""
        root = Path(request.options.dir)
        entries = list_entries(root)
        allowed = {e["name"].casefold() for e in entries}
        folders = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        merged, problems = [], []
        for at in range(0, len(entries), BATCH):
            batch = entries[at:at + BATCH]
            raw = self.ask(request.id, step.index, self.openclaw, "propose",
                           prompts.files_prompt(request.text, batch, folders, feedback), prompts.parse_actions)
            listing = "\n".join(json.dumps(e, ensure_ascii=False) for e in batch)
            result = "\n".join(json.dumps(a, ensure_ascii=False) for a in raw) or "바꿀 파일 없음"
            if len(result) > REVIEW_RESULT_LIMIT:
                step.data["partial_review"] = True
            review = self.ask(request.id, step.index, self.openclaw, "review", prompts.review_prompt(
                request.text, "폴더의 파일을 옮기거나 정리하는 작업 목록 제안(아직 실행하지 않음)",
                clip(listing, REVIEW_CONTEXT_LIMIT), clip(result, REVIEW_RESULT_LIMIT)), prompts.parse_review)
            if not review.passed:
                problems.append(review.reason)
            merged += raw
            folders += [a["dst"].strip("/\\") for a in raw if a["op"] == "mkdir" and a["dst"] not in folders]
        for a in merged:
            name = a["src"].removeprefix("./").casefold()
            if a["op"] in ("move", "copy") and name not in allowed:
                problems.append(f"목록에 없는 파일입니다: {a['src']}")
        try:
            rows = actions.validate(root, merged)
        except (actions.ActionError, OSError) as e:
            return [], "\n".join([*problems, str(e)])
        return rows, "\n".join(problems)
