"""조사 결과의 주장을 출처 본문과 비교한다."""
import re
from collections.abc import Callable
from dataclasses import replace
from urllib.parse import quote, unquote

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


_URL = re.compile(r"https?://[^\s<>\"`|\\]+")
_TRAILING = ".,;:!?*_/"
_ENCODED = re.compile(r"(?:%[89A-Fa-f][0-9A-Fa-f])+")
_HANGUL = r"\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3"
# 확인된 URL 뒤에 이것이 오면 URL이 끝난 것이다. 다른 글자가 이어지면 다른 문서의 주소로 본다.
_END = (r"/?[*_.,;:!?]*(?:\Z|(?<=[,;])https?://|['’](?![0-9A-Za-z])|[\s<>)\]\"`|\\\u3000-\u303f\uff00-\uffef“”‘…])"
        rf"|/?\*+[{_HANGUL}\[(]")
# 영문이나 숫자로 끝나는 URL에는 조사나 설명이 바로 붙을 수 있다.
_ATTACHED = rf"[{_HANGUL}\[]|\([{_HANGUL}]"


def _decode(text: str) -> str:
    """%ED%95%9C를 한으로 바꾼다. UTF-8이 아닌 표기는 그대로 둔다."""
    def decode(found):
        try:
            return unquote(found[0], errors="strict")
        except UnicodeDecodeError:
            return found[0]
    return _ENCODED.sub(decode, text)


def _pattern(url: str) -> str:
    """확인된 URL을 글에서 찾는 정규식. 한글은 그대로 쓴 것과 퍼센트로 쓴 것을 모두 찾는다."""
    end = f"{_END}|{_ATTACHED}" if re.search(r"[0-9A-Za-z)]\Z", url) else _END
    return "".join(re.escape(c) if c.isascii() else f"(?:{c}|(?i:{quote(c)}))" for c in url) + f"(?={end})"


def citation_problem(text: str, confirmed: set[str]) -> str:
    """본문이 확인된 출처만 쓰는지 검사한다. 문제가 없으면 빈 문자열."""
    urls = sorted((_decode(u).rstrip(_TRAILING) for u in confirmed), key=len, reverse=True)
    rest, cited = re.subn("|".join(map(_pattern, urls)), " ", text)
    if unknown := sorted({u.rstrip(_TRAILING + ")]'’") for u in _URL.findall(rest)}):
        return ("확인된 출처가 아닌 URL이 있습니다. 확인된 주장의 URL만 그대로 쓰고 뒤에 한 칸을 띄우세요: "
                + ", ".join(unknown))
    if not cited:
        return "출처 URL이 없습니다. 각 사실 뒤에 확인된 주장의 URL을 쓰세요."
    return ""
