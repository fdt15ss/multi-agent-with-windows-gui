"""LangGraph 처리 흐름. 다음 노드는 모델이 아니라 코드가 정한다.

interrupt로 질문하는 노드는 재개할 때 처음부터 다시 실행되므로 다른 일을 하지 않는다.
"""
from __future__ import annotations

import functools
from dataclasses import asdict
from typing import TYPE_CHECKING, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import prompts
from .inputs import InputError
from .policy import initial_visibility
from .prompts import Claim, FormatError, Review, clip
from .research import CONFIRMED, MAX_CLAIMS, UNREACHABLE, citation_problem, to_markdown, verify_claims

if TYPE_CHECKING:
    from .orchestrator import Orchestrator

REVIEW_RESULT_LIMIT = 5000
REVIEW_CONTEXT_LIMIT = 7000


class State(TypedDict, total=False):
    request_id: str
    index: int
    attempt: int
    feedback: str
    draft: str
    use_openclaw: bool
    failure: str


def build_graph(o: Orchestrator, checkpointer):
    from .orchestrator import AgentUnavailable, StepFailed

    builder = StateGraph(State)

    def node(*targets):
        """노드를 등록하고, 예상한 실패를 fail 노드로 보낸다."""
        def register(fn):
            @functools.wraps(fn)
            def run(state: State):
                try:
                    return fn(state)
                except (AgentUnavailable, StepFailed, FormatError, InputError) as e:
                    return Command(goto="fail", update={"failure": str(e)})
            run.__annotations__ = {"state": State, "return": Command[Literal[(*targets, "fail")]]}
            builder.add_node(fn.__name__, run)
            return run
        return register

    def current(state):
        return o.store.get(state["request_id"]), o.store.steps(state["request_id"])[state["index"]]

    def complete(state, step):
        step.status, step.reason = "done", ""
        o.store.update_step(state["request_id"], step)
        return Command(goto="step", update={"index": state["index"] + 1, "attempt": 0, "feedback": "",
                                            "draft": "", "use_openclaw": False})

    def set_visibility(request_id, visibility):
        o.store.update(request_id, visibility=visibility)
        o.ui.say("[분류] " + ("공개" if visibility == "public" else "비공개 (이 컴퓨터에서만 처리)"))
        return Command(goto="prepare")

    @node("ask_public", "prepare")
    def judge(state):
        request = o.store.get(state["request_id"])
        visibility = initial_visibility(request.options, lambda: o.classify(request))
        if visibility == "unsure":
            return Command(goto="ask_public")
        return set_visibility(request.id, visibility)

    @node("prepare")
    def ask_public(state):
        yes = interrupt({"question": "개인정보가 있는지 확실하지 않습니다. 외부 모델에 보내도 될까요?"})
        return set_visibility(state["request_id"], "public" if yes else "private")

    @node("plan")
    def prepare(state):
        request = o.store.get(state["request_id"])
        o.store.update(request.id, context=o.load_context(request))
        return Command(goto="plan")

    @node("step")
    def plan(state):
        o.make_plan(state["request_id"])
        steps = o.store.steps(state["request_id"])
        o.ui.say("[계획] " + "  ".join(f"{s.index + 1}. {clip(s.goal, 60)}" for s in steps))
        return Command(goto="step")

    @node("work", "research", "finish")
    def step(state):
        steps = o.store.steps(state["request_id"])
        if state["index"] >= len(steps):
            return Command(goto="finish")
        now = steps[state["index"]]
        o.ui.say(f"[{now.index + 1}/{len(steps)}] {clip(now.goal, 80)}")
        if now.mode == "files":
            raise StepFailed("아직 지원하지 않는 작업입니다.")
        return Command(goto={"text": "work", "research": "research"}[now.mode])

    @node("review", "ask_fallback")
    def work(state):
        request, now = current(state)
        local = request.visibility != "public" or state.get("use_openclaw")
        agent = o.openclaw if local else o.hermes
        o.ui.say(f"  {'재작업' if state['attempt'] else '작업'}: {agent.name}")
        prompt = prompts.work_prompt(request.text, now.goal, o.context_for(request, now.index),
                                     state.get("feedback", ""))
        try:
            draft = o.ask(request.id, now.index, agent, "work", prompt, prompts.parse_text)
        except (AgentUnavailable, FormatError) as e:
            if local:
                raise
            return Command(goto="ask_fallback", update={"failure": str(e)})
        now.worker = agent.name
        o.store.update_step(request.id, now)
        return Command(goto="review", update={"draft": draft})

    @node("work")
    def ask_fallback(state):
        if not interrupt({"question": f"{state['failure']} OpenClaw로 대신 처리할까요?"}):
            raise StepFailed(state["failure"])
        return Command(goto="work", update={"use_openclaw": True, "failure": ""})

    @node("work", "step")
    def review(state):
        request, now = current(state)
        draft = state["draft"]
        researched = [s for s in o.store.steps(request.id)[:now.index] if s.mode == "research"]
        problem = researched and citation_problem(
            draft, {c["url"] for s in researched for c in s.data["claims"] if c["verdict"] == CONFIRMED})
        if problem:
            verdict = Review(False, problem)
        else:
            verdict = o.ask(request.id, now.index, o.openclaw, "review", prompts.review_prompt(
                request.text, now.goal, clip(o.context_for(request, now.index), REVIEW_CONTEXT_LIMIT),
                clip(draft, REVIEW_RESULT_LIMIT)), prompts.parse_review)
        if len(draft) > REVIEW_RESULT_LIMIT:
            now.data["partial_review"] = True
        now.result = draft
        o.ui.say("  검수: " + ("합격" if verdict.passed else f"불합격 ({clip(verdict.reason, 200)})"))
        if verdict.passed:
            return complete(state, now)
        now.reason = verdict.reason
        o.store.update_step(request.id, now)
        if state["attempt"]:
            raise StepFailed(f"재작업 후에도 검수에서 불합격했습니다: {verdict.reason}")
        return Command(goto="work", update={"attempt": 1, "feedback": verdict.reason})

    @node("verify")
    def research(state):
        request, now = current(state)
        o.ui.say(f"  {'재조사' if state['attempt'] else '조사'}: hermes")
        kept = [c for c in now.data.get("claims", ()) if c["verdict"] == CONFIRMED]
        found = o.ask(request.id, now.index, o.hermes, "research", prompts.claims_prompt(
            request.text, now.goal, o.context_for(request, now.index), state.get("feedback", "")),
            prompts.parse_claims)
        now.data["claims"] = (kept + [asdict(c) for c in found])[:MAX_CLAIMS]
        now.worker = o.hermes.name
        o.store.update_step(request.id, now)
        return Command(goto="verify")

    @node("research", "step")
    def verify(state):
        request, now = current(state)
        claims = [Claim(**c) for c in now.data["claims"]]
        o.ui.say(f"  출처 확인: 주장 {sum(not c.verdict for c in claims)}개")

        def judge(claim, text):
            return o.ask(request.id, now.index, o.openclaw, "verify",
                         prompts.verdict_prompt(claim, text), prompts.parse_verdict)

        claims = [c for c in claims if c.verdict] + verify_claims([c for c in claims if not c.verdict], o.fetch, judge)
        confirmed = [c for c in claims if c.verdict == CONFIRMED]
        rejected = [c for c in claims if c.verdict not in (CONFIRMED, UNREACHABLE)]
        now.data["claims"] = [asdict(c) for c in claims]
        now.result = to_markdown(confirmed)
        o.store.update_step(request.id, now)
        o.ui.say(f"  확인 {len(confirmed)}개, 확인하지 못함 {len(claims) - len(confirmed)}개")
        if state["attempt"] == 0 and (rejected or not confirmed):
            problems = "\n".join(f"- {c.verdict}: {c.text} ({c.url})" for c in claims if c.verdict != CONFIRMED)
            return Command(goto="research", update={"attempt": 1, "feedback":
                           "다음 주장은 출처에서 확인되지 않았다. 이것을 대신할 주장만 새로 찾는다. "
                           "이미 확인된 다른 주장은 다시 쓰지 않는다.\n" + problems})
        if not confirmed:
            raise StepFailed("출처에서 확인된 주장이 없습니다.")
        return complete(state, now)

    @node()
    def finish(state):
        o.store.update(state["request_id"], status="done")
        return Command(goto=END)

    @node()
    def fail(state):
        rid = state["request_id"]
        steps = o.store.steps(rid)
        if state["index"] < len(steps):
            now = steps[state["index"]]
            now.status, now.reason = "failed", state["failure"]
            o.store.update_step(rid, now)
        o.store.update(rid, status="failed", error=state["failure"])
        return Command(goto=END)

    builder.add_edge(START, "judge")
    return builder.compile(checkpointer=checkpointer)
