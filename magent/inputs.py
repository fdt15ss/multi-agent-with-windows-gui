"""첨부 파일 읽기와 나누기."""
from pathlib import Path

CHUNK = 12000


class InputError(ValueError):
    pass


def read_attachment(path: Path) -> str:
    if path.suffix.lower() not in (".txt", ".md"):
        raise InputError(f"텍스트(.txt)와 마크다운(.md) 파일만 첨부할 수 있습니다: {path}")
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError(f"UTF-8로 저장된 파일이 아닙니다. UTF-8로 다시 저장해 주세요: {path}") from None
    except OSError as e:
        raise InputError(f"파일을 읽을 수 없습니다: {path} ({e.strerror})") from None
    if not text.strip():
        raise InputError(f"파일이 비어 있습니다: {path}")
    return text


def split_text(text: str, size: int = CHUNK) -> list[str]:
    parts = []
    while len(text) > size:
        cut = text.rfind("\n", size // 2, size) + 1 or size
        parts.append(text[:cut])
        text = text[cut:]
    return parts + [text]
