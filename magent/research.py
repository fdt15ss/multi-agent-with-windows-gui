"""조사 결과의 주장을 출처 본문과 비교한다."""
import re
from collections.abc import Callable
from dataclasses import replace

from .prompts import Claim
from .sources import SourcePage, excerpt

CONFIRMED, UNREACHABLE = "확인", "확인 불가"
MAX_CLAIMS = 8


def verify_claims(claims: list[Claim], fetch: Callable[[str], SourcePage],
                  judge: Callable[[Claim, str], str]) -> list[Claim]:
    pages: dict[str, SourcePage] = {}
    out = []
    for claim in claims:
        if claim.url not in pages:
            pages[claim.url] = fetch(claim.url)
        page = pages[claim.url]
        out.append(replace(claim, verdict=judge(claim, excerpt(page.text, claim.quote)) if page.ok else UNREACHABLE))
    return out


def to_markdown(claims: list[Claim]) -> str:
    return "\n".join(f"- {c.text} (출처: {c.url})" for c in claims)


def citation_problem(text: str, confirmed: set[str]) -> str:
    """본문이 확인된 출처만 쓰는지 검사한다. 문제가 없으면 빈 문자열."""
    found = {u.rstrip(".,;:!?*_") for u in re.findall(r"https?://[^\s<>\[\]()\"'`|]+", text)}
    known = {re.match(r"[^\s<>\[\]()\"'`|]+", u).group().rstrip(".,;:!?*_") for u in confirmed}
    if unknown := sorted(found - known):
        return "확인된 출처가 아닌 URL이 있습니다. 확인된 주장의 URL만 쓰세요: " + ", ".join(unknown)
    if not found:
        return "출처 URL이 없습니다. 각 사실 뒤에 확인된 주장의 URL을 쓰세요."
    return ""
