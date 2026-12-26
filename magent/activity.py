"""에이전트 호출 기록을 사람이 읽을 글로 바꾼다."""
from .prompts import FormatError, extract_json
from .text import printable

AGENTS = {"hermes": "Hermes", "openclaw": "OpenClaw"}
PURPOSES = {"clarify": "질문 판단", "visibility": "공개 여부 판단", "summary": "첨부 요약", "plan": "계획", "work": "작업", "review": "검수",
            "research": "조사", "verify": "출처 확인", "propose": "파일 작업 제안"}
TOOLS = {"web_search": "검색", "web_extract": "페이지 열기"}


def tool_line(name: str, label: str) -> str:
    return f"{TOOLS.get(name, name)}: {label}"


def _short(text: str, limit: int = 120) -> str:
    text = " ".join(printable(text, keep="\n\t").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _meaning(purpose: str, data: dict) -> str:
    if purpose == "visibility":
        return {"public": "공개", "private": "비공개", "unsure": "확실하지 않음"}[data["visibility"]]
    if purpose == "clarify":
        return f"질문 {len(data['questions'])}개" if data["questions"] else "질문 없음"
    if purpose == "plan":
        return f"{len(data['steps'])}단계"
    if purpose == "review":
        return "합격" if data["verdict"] == "pass" else f"불합격: {data['reason']}"
    if purpose == "research":
        return f"주장 {len(data['claims'])}개"
    if purpose == "propose":
        return f"작업 {len(data['actions'])}개"
    return data["verdict"]


def summarize(call: dict, working: bool) -> str:
    """목록에 보여줄 한 줄."""
    if call["ok"] is None:
        return "답을 기다리는 중…" if working else "중단됨"
    if not call["ok"]:
        return _short(f"오류: {call['error']}")
    response = call["response"] or ""
    if call["purpose"] not in ("work", "summary"):
        try:
            return _short(_meaning(call["purpose"], extract_json(response)))
        except (FormatError, KeyError, TypeError):
            pass
    return _short(response)


def details(call: dict) -> str:
    if call["prompt"] is None:
        return "이 기능이 생기기 전의 의뢰라 주고받은 내용을 저장하지 않았습니다."
    parts = [("보낸 지시", call["prompt"]), ("쓴 도구", "\n".join(tool_line(*t) for t in call["tools"])),
             ("받은 답", call["response"]), ("오류", call["error"])]
    return printable("\n\n".join(f"━━ {title} ━━\n{text}" for title, text in parts if text), keep="\n\t")


def totals(calls: list[dict], visibility: str | None) -> str:
    parts = []
    for key, name in AGENTS.items():
        mine = [c for c in calls if c["agent"] == key]
        parts.append(f"{name} {len(mine)}번" + (f" · {sum(c['seconds'] or 0 for c in mine):.0f}초" if mine else ""))
        if key == "hermes" and not mine and visibility == "private":
            parts[-1] += " (외부로 보내지 않음)"
    return "     ".join(parts)
