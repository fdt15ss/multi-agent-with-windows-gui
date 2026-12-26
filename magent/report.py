"""결과 문서 작성."""
from pathlib import Path

from .research import CONFIRMED
from .store import Request, Step

TITLES = {"done": "결과", "failed": "실패", "cancelled": "취소"}


def _labels(request: Request, steps: list[Step]) -> list[str]:
    labels = [s.data["notice"] for s in steps if s.data.get("notice")]
    if request.kind == "other":
        labels.append("실험적: 정식으로 지원하지 않는 유형의 의뢰입니다. 결과를 꼭 확인하세요.")
    if any(s.worker == "openclaw" for s in steps):
        labels.append("동일 모델 검수: 작업과 검수를 같은 모델이 해서 오류를 놓쳤을 가능성이 더 큽니다.")
    if any(s.data.get("partial_review") for s in steps):
        labels.append("앞부분만 검수: 결과가 길어 뒷부분은 검수하지 못했습니다.")
    if any(s.data.get("context_cut") for s in steps):
        labels.append("자료 일부만 사용: 첨부나 이전 결과가 길어 일부가 빠졌습니다. 나눠서 의뢰하면 더 정확합니다.")
    if request.visibility == "public" and steps and all(s.mode != "research" for s in steps):
        labels.append("출처 자동 확인을 하지 않았습니다. 중요한 사실은 직접 확인하세요.")
    return labels


def render_result(request: Request, steps: list[Step]) -> str:
    title = f"# {TITLES.get(request.status, '진행 중')}: {request.id}"
    return f"{title}\n\n**의뢰:** {request.text}\n\n{render_body(request, steps)}"


def render_body(request: Request, steps: list[Step]) -> str:
    parts = [f"**이유:** {request.error}"] if request.error else []
    parts += [f"**확인한 내용:** {q} → {a or '(답하지 않음)'}" for q, a in request.answers]
    parts += [f"> {label}" for label in _labels(request, steps)]
    done = [s for s in steps if s.status == "done"]
    if done:
        if request.status != "done":
            parts.append("## 취소하기 전까지의 결과" if request.status == "cancelled" else "## 마지막으로 합격한 단계의 결과")
        parts += [f"## 파일 작업\n\n{s.result}" for s in done[:-1] if s.mode == "files"]
        parts.append(done[-1].result)
        if request.status == "done" and any(s.mode == "files" and s.result.startswith("- ") for s in done):
            parts.append(f"파일을 원래대로 돌리려면 창에서 [파일 되돌리기]를 누르거나 `magent undo {request.id}`를 실행하세요.")
    parts += [f"## 불합격한 초안\n\n{s.result}" for s in steps if s.status == "failed" and s.result]
    claims = [c for s in steps for c in s.data.get("claims", ())]
    confirmed = [c for c in claims if c["verdict"] == CONFIRMED]
    known = {c["text"] for c in confirmed}
    dropped = [c for s in steps for c in s.data.get("dropped", ())]
    others = list({c["text"]: c for c in dropped + claims if c["text"] not in known}.values())
    if confirmed:
        parts.append("## 출처\n\n" + "\n".join(f"- {c['url']} — {c['text']}" for c in confirmed))
    if others:
        parts.append("## 확인하지 못한 주장\n\n" + "\n".join(
            f"- [{c['verdict'] or '판정 전'}] {c['text']} ({c['url']})" for c in others))
    return "\n\n".join(parts) + "\n"


def write_result(root: Path, request: Request, steps: list[Step]) -> Path:
    path = root / request.id / "result.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_result(request, steps), encoding="utf-8", newline="\n")
    return path
