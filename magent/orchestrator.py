"""의뢰 시작과 재개, 질문 전달, 에이전트 호출과 기록."""
import json
import time
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from langsmith import tracing_context

from . import actions, prompts
from .activity import tool_line
from .agents import HERMES_TIMEOUT, OPENCLAW_TIMEOUT
from .config import DATA_DIR
from .graph import build_graph
from .inputs import CHUNK, InputError, list_entries, read_attachment, split_text
from .prompts import FormatError, clip
from .sources import fetch_text
from .store import Options, Request, Step, Store

CONTEXT_LIMIT = 12000
PREVIOUS_LIMIT = 6000
REVIEW_RESULT_LIMIT = 6000
BATCH = 40


class UI(Protocol):
    def say(self, message: str) -> None: ...
    def confirm(self, question: str, lines: Sequence[str] = ()) -> bool: ...
    def ask(self, questions: Sequence[str]) -> list[str]: ...  # 빈 답은 알아서 정하라는 뜻


class AgentUnavailable(Exception):
    pass


class StepFailed(Exception):
    pass


class Paused(Exception):
    """로컬 모델이 응답하지 않아 멈췄다. 의뢰는 진행 중으로 남아 이어서 할 수 있다."""


class Orchestrator:
    def __init__(self, store: Store, hermes, openclaw, ui: UI, checkpointer=None,
                 check_hermes: Callable[[], str | None] = lambda: None, fetch=fetch_text,
                 trash_dir: Path = DATA_DIR / "trash", sleep=time.sleep,
                 before_call: Callable[[], None] = lambda: None):
        self.store = store
        self.hermes = hermes
        self.openclaw = openclaw
        self.ui = ui
        self.sleep = sleep
        self.before_call = before_call  # 중단하려면 여기서 KeyboardInterrupt를 낸다
        self.fetch = fetch
        self.trash_dir = trash_dir
        self.check_hermes = check_hermes
        self._hermes_checked = False
        self.graph = build_graph(self, checkpointer or InMemorySaver())

    # 의뢰 ------------------------------------------------------------------

    def submit(self, text: str, options: Options) -> str:
        return self.store.create(text, options)

    def execute(self, request_id: str) -> str:
        """새 의뢰를 시작하거나 중단된 의뢰를 이어서 실행하고 최종 상태를 반환한다. OpenClaw가 응답하지 않으면 Paused."""
        status = self.store.get(request_id).status
        if status != "running":
            return status  # 끝났거나, 파일 작업이 중간에 끊겨 자동으로 이어가면 안 되는 의뢰
        config = {"configurable": {"thread_id": request_id}, "recursion_limit": 500}
        # 추적이 켜지면 비공개 의뢰가 외부로 나갈 수 있으므로 환경 변수와 상관없이 끈다.
        with tracing_context(enabled=False):
            state = self.graph.get_state(config)
            # 노드가 끝난 직후 꺼지면 next가 비어 보이므로, 시작한 적이 있으면 항상 이어서 실행한다.
            started = state.next or state.values
            payload = None if started else {"request_id": request_id, "index": 0, "attempt": 0}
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
        if request.status != "applying" and not any(r.status in ("done", "applying") for r in rows):
            raise InputError("되돌릴 파일 작업이 없습니다.")
        if not Path(request.options.dir).is_dir():
            raise InputError(f"폴더를 찾을 수 없습니다: {request.options.dir}")
        problems = actions.undo(Path(request.options.dir), rows, self.trash_dir / request_id,
                                lambda seq, **f: self.store.update_action(request_id, seq, **f))
        # 되돌린 의뢰를 resume이 다시 실행하지 않도록 끝난 상태로 바꾼다.
        self.store.update(request_id, status="cancelled", error=(
            "파일 작업 일부를 되돌리지 못했습니다." if problems else "파일 작업을 되돌렸습니다."))
        return problems

    def _answer(self, ask: dict) -> bool | list[str]:
        if "questions" in ask:
            return [clip(a.strip(), 1000) for a in self.ui.ask(ask["questions"])]
        return self.ui.confirm(ask["question"], ask.get("lines", ()))

    # 에이전트 호출 ----------------------------------------------------------

    def ask(self, request_id: str, step_index: int | None, agent, purpose: str, prompt: str, parser):
        """형식이 틀리면 한 번 다시 요청한다. 통신이 끝내 실패하면 AgentUnavailable이나 Paused."""
        error = ""
        for _ in range(2):
            note = error and f"\n\n이전 답의 형식이 틀렸다({error}). 지정한 형식을 정확히 지킨다."
            result, seq = self._call(request_id, step_index, agent, purpose, prompt + note)
            try:
                return parser(result.text)
            except FormatError as e:
                error = str(e)
                self.store.update_call(seq, ok=False, error=f"형식 오류: {error}")
        raise FormatError(f"{agent.name} 응답 형식 오류: {error}")

    def _call(self, request_id, step_index, agent, purpose, prompt):
        is_hermes = agent is self.hermes
        if is_hermes and not self._hermes_checked:
            problem = self.check_hermes()
            if problem:
                raise AgentUnavailable(f"Hermes를 안전하게 쓸 수 없습니다. {problem}")
            self._hermes_checked = True
        result, seq = self._run(request_id, step_index, agent, purpose, prompt)
        if not result.ok and result.retryable:
            self.ui.say(f"  {result.error}. 10초 뒤 다시 시도합니다.")
            self.sleep(10)
            result, seq = self._run(request_id, step_index, agent, purpose, prompt)
        if not result.ok:
            error = result.error + "." * (not result.error.endswith("."))
            if is_hermes:
                raise AgentUnavailable(error)
            error += " Ollama와 OpenClaw가 실행 중인지 `magent doctor`로 확인하세요."
            raise Paused(error) if result.retryable else AgentUnavailable(error)
        return result, seq

    def _run(self, request_id, step_index, agent, purpose, prompt):
        """한 번 부르고, 주고받은 내용을 활동 기록에 남긴다."""
        self.before_call()
        is_hermes = agent is self.hermes
        seq = self.store.start_call(request_id, step_index, agent.name, purpose, prompt)
        tools, started = [], time.monotonic()

        def on_tool(name, label):
            tools.append([name, label])
            self.store.update_call(seq, tools=tools)
            self.ui.say(f"    {tool_line(name, clip(label, 100))}")

        try:
            result = agent.run(prompt, is_hermes, HERMES_TIMEOUT if is_hermes else OPENCLAW_TIMEOUT, on_tool)
        except BaseException:
            self.store.update_call(seq, ok=False, seconds=time.monotonic() - started, error="중단됨")
            raise
        self.store.update_call(seq, ok=result.ok, seconds=result.seconds, error=result.error, response=result.text)
        return result, seq

    # 노드가 쓰는 작업 --------------------------------------------------------

    def questions_for(self, request: Request) -> list[str]:
        """처리하기 전에 사용자에게 물을 것. 외부로 보내도 되는지 정하기 전이므로 로컬 모델에게만 묻는다."""
        try:
            return self.ask(request.id, None, self.openclaw, "clarify", prompts.clarify_prompt(
                request.text, clip(request.context or "", CONTEXT_LIMIT)),
                prompts.parse_questions)
        except FormatError:
            return []  # 질문은 없어도 처리할 수 있다

    def classify(self, request: Request) -> str:
        return self.ask(request.id, None, self.openclaw, "visibility",
                        prompts.visibility_prompt(request.full_text), prompts.parse_visibility)

    def load_context(self, request: Request) -> str:
        """첨부를 읽는다. 합쳐서 한도를 넘으면 한도에 들어올 때까지 로컬 모델로 요약한다."""
        texts = {f"{i}. {Path(name).name}": read_attachment(Path(name))
                 for i, name in enumerate(request.options.files, 1)}
        for _ in range(3):
            joined = "\n\n".join(f"# {name}\n{text}" for name, text in texts.items())
            if len(joined) <= CONTEXT_LIMIT:
                return joined
            chunks = {name: split_text(text, CHUNK) for name, text in texts.items()}
            self.ui.say(f"[첨부] 길어서 {sum(map(len, chunks.values()))}개로 나눠 요약합니다.")
            texts = {name: "\n\n".join(self.ask(request.id, None, self.openclaw, "summary",
                                                prompts.summary_prompt(c), prompts.parse_text) for c in parts)
                     for name, parts in chunks.items()}
        return "\n\n".join(f"# {name}\n{text}" for name, text in texts.items())

    def make_plan(self, request_id: str) -> None:
        request = self.store.get(request_id)
        options, private = request.options, request.visibility == "private"
        try:
            plan = self.ask(request.id, None, self.openclaw, "plan",
                            prompts.plan_prompt(request.full_text, request.visibility, bool(options.dir)),
                            prompts.parse_plan)
            kind, steps = plan.kind, plan.steps
        except FormatError:
            kind, steps = "other", [Step(0, request.text, "files" if options.dir else "text")]
        wants_files = kind == "files" or any(s.mode == "files" for s in steps)
        if options.dir and wants_files:
            # 파일 작업은 한 단계로 합치고, 그 뒤에 이어지는 글쓰기는 남긴다.
            last = max((s.index for s in steps if s.mode == "files"), default=len(steps))
            after = [s.goal for s in steps if s.index > last]
            kind, steps = "files", [Step(0, request.text, "files"),
                                    *(Step(i, goal, "text") for i, goal in enumerate(after, 1))]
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
        if options.dir and kind != "files":
            note = "지정한 폴더에는 파일 작업을 하지 않았습니다."
            steps[0].data["notice"] = " ".join(filter(None, [steps[0].data.get("notice"), note]))
            self.ui.say(note)
        self.store.save_steps(request_id, steps)
        self.store.update(request_id, kind=kind)

    def context_for(self, request: Request, step: Step) -> str:
        """첨부와 이전 단계의 결과를 합친다. 한도를 넘어 잘리면 단계에 표시하고 알린다."""
        done = [s for s in self.store.steps(request.id) if s.index < step.index]
        room, parts, cut = PREVIOUS_LIMIT, [], False
        for s in reversed(done):  # 최근 결과를 먼저 담는다
            text = f"# 이전 단계: {clip(s.goal, 200)}\n{s.result}"
            part = clip(text, room) if room > 300 else ""
            cut |= part != text
            room -= len(part)
            parts.insert(0, part)
        if any(s.mode == "research" for s in done):
            parts.append("위 조사 결과 중 확인된 주장만 쓰고, 각 사실 뒤에 출처 URL을 그대로 유지한다.")
        previous = "\n\n".join(filter(None, parts))
        attached = clip(request.context or "", CONTEXT_LIMIT - len(previous) - 2)
        cut |= attached != (request.context or "")
        if cut and not step.data.get("context_cut"):
            step.data["context_cut"] = True
            self.ui.say("  자료가 길어 일부만 사용합니다.")
        return "\n\n".join(filter(None, [attached, previous]))

    def propose(self, request: Request, step: Step, feedback: str) -> tuple[list, str]:
        """파일 작업을 묶음별로 제안받아 검수하고 합친다. (작업 목록, 문제)를 반환한다."""
        root = Path(request.options.dir)
        entries = list_entries(root)
        context = request.context or ""
        # 자모가 분리된(NFD) 이름을 모델이 합쳐서 답해도 실제 이름을 찾는다.
        real = {unicodedata.normalize("NFC", e["name"]).casefold(): e["name"] for e in entries}
        folders = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        merged, problems = [], []
        for at in range(0, len(entries), BATCH):
            batch = entries[at:at + BATCH]
            raw = self.ask(request.id, step.index, self.openclaw, "propose",
                           prompts.files_prompt(request.full_text, batch, folders, context, feedback), prompts.parse_actions)
            listing = "\n".join(json.dumps(e, ensure_ascii=False) for e in batch)
            result = "\n".join(json.dumps(a, ensure_ascii=False) for a in raw) or "바꿀 파일 없음"
            if len(result) > REVIEW_RESULT_LIMIT:
                step.data["partial_review"] = True
            seen = clip("\n\n".join(filter(None, [listing, context])), CONTEXT_LIMIT)
            review = self.ask(request.id, step.index, self.openclaw, "review", prompts.plan_review_prompt(
                request.full_text, seen, clip(result, REVIEW_RESULT_LIMIT)), prompts.parse_review)
            if not review.passed:
                problems.append(review.reason)
            merged += raw
            folders += [a["dst"].strip("/\\") for a in raw if a["op"] == "mkdir" and a["dst"] not in folders]
        for a in merged:
            if a["op"] in ("move", "copy"):
                name = real.get(unicodedata.normalize("NFC", a["src"].removeprefix("./")).casefold())
                if name is None:
                    problems.append(f"목록에 없는 파일입니다: {a['src']}")
                a["src"] = name or a["src"]
        try:
            rows = actions.validate(root, merged)
        except (actions.ActionError, OSError) as e:
            return [], "\n".join([*problems, str(e)])
        return rows, "\n".join(problems)
