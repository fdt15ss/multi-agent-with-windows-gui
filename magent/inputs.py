"""첨부 파일 읽기와 나누기, 폴더의 파일 목록."""
import stat
import time
from pathlib import Path

CHUNK = 12000
MAX_FILES = 200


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


def list_entries(root: Path) -> list[dict]:
    """바로 아래의 일반 파일만. 숨김 파일과 링크는 뺀다. 내용은 읽지 않는다."""
    entries = []
    try:
        for path in sorted(root.iterdir(), key=lambda p: p.name):
            info = path.lstat()
            hidden = path.name.startswith(".") or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
            if stat.S_ISREG(info.st_mode) and not hidden:
                entries.append({"name": path.name, "size": info.st_size,
                                "modified": time.strftime("%Y-%m-%d", time.localtime(info.st_mtime))})
    except OSError as e:
        raise InputError(f"폴더를 읽을 수 없습니다: {root} ({e.strerror})") from None
    if len(entries) > MAX_FILES:
        raise InputError(f"파일이 {len(entries)}개입니다. 한 번에 {MAX_FILES}개까지만 정리할 수 있습니다.")
    return entries
