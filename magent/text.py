"""화면에 보여줄 글."""


def printable(text: str, keep: str = "") -> str:
    """화면을 조작할 수 있는 제어 문자를 눈에 보이는 표기로 바꾼다."""
    return "".join(c if c.isprintable() or c in keep else repr(c)[1:-1] for c in text)
