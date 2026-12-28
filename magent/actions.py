"""모델이 제안한 파일 작업의 검사, 실행, 되돌리기. 모든 작업은 지정한 폴더 안으로 제한한다."""
import contextlib
import hashlib
import io
import os
import re
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from .store import ActionRow

RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
            *(f"{n}{i}" for n in ("COM", "LPT") for i in "123456789¹²³")}


class ActionError(ValueError):
    pass


def _clean(path: str) -> str:
    """폴더 기준 상대 경로로 정리한다. 밖을 가리키거나 Windows에서 위험한 이름은 거부한다."""
    text = path.replace("\\", "/")
    text = text[2:] if text.startswith("./") else text
    text = text[:-1] if len(text) > 1 and text.endswith("/") else text
    for part in text.split("/"):
        if (part in ("", ".", "..") or part[-1] in ". " or re.search(r'[<>:"|?*\x00-\x1f\x7f]', part)
                or part.split(".")[0].rstrip().upper() in RESERVED):
            raise ActionError(f"쓸 수 없는 경로입니다: {path!r}")
    return text


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _kind(root: Path, rel: str) -> str:
    """none, file, dir, other. 경로 중간이나 끝에 링크가 있으면 other."""
    path = root
    for part in rel.split("/"):
        path = path / part
        if _is_link(path):
            return "other"
    if not os.path.lexists(path):
        return "none"
    mode = path.lstat().st_mode
    return "file" if stat.S_ISREG(mode) else "dir" if stat.S_ISDIR(mode) else "other"


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def validate(root: Path, raw: list[dict]) -> list[ActionRow]:
    """앞선 작업이 실행됐다고 가정하며 검사한다. 하나라도 틀리면 전체를 거부한다."""
    root = root.resolve(strict=True)
    planned: dict[str, str] = {}  # casefold한 경로 → 앞선 작업 뒤의 상태

    def kind(rel):
        return planned.get(rel.casefold()) or _kind(root, rel)

    rows = []
    for item in raw:
        op, dst = item["op"], _clean(item["dst"])
        src = _clean(item["src"]) if op in ("move", "copy") else ""
        if op == "mkdir" and kind(dst) == "dir":
            continue
        if kind(dst) != "none":
            raise ActionError(f"이미 있는 이름입니다: {dst}")
        parent = dst.rpartition("/")[0]
        if parent and kind(parent) != "dir":
            raise ActionError(f"폴더가 없습니다: {parent}")
        if src and kind(src) != "file":
            raise ActionError(f"일반 파일이 아니거나 없습니다: {src}")
        if op == "move":
            planned[src.casefold()] = "none"
        planned[dst.casefold()] = "dir" if op == "mkdir" else "file"
        rows.append(ActionRow(len(rows), op, src, dst, item.get("content", "") if op == "write" else ""))
    return rows


def _expected_hash(root: Path, row: ActionRow) -> str:
    if row.op == "write":
        return hashlib.sha256(row.content.encode("utf-8")).hexdigest()
    return "" if row.op == "mkdir" else _sha256(root / row.src)


def _create(dst: Path, source: BinaryIO) -> None:
    """새 파일을 만든다. 끝까지 쓰지 못하면 남기지 않는다."""
    out = dst.open("xb")  # 여기서 실패하면 다른 프로그램이 만든 파일이므로 지우지 않는다
    try:
        with out:
            shutil.copyfileobj(source, out)
    except BaseException:
        with contextlib.suppress(OSError):
            dst.unlink()
        raise


def _run(root: Path, row: ActionRow) -> None:
    dst = root / row.dst
    if row.op == "mkdir":
        dst.mkdir()
    elif row.op == "move":
        if os.path.lexists(dst):
            raise FileExistsError(f"이미 있는 이름입니다: {row.dst}")
        os.rename(root / row.src, dst)
    elif row.op == "copy":
        with (root / row.src).open("rb") as source:
            _create(dst, source)
    else:
        _create(dst, io.BytesIO(row.content.encode("utf-8")))


def apply(root: Path, rows: list[ActionRow], record: Callable[..., None]) -> None:
    root = root.resolve(strict=True)
    again = validate(root, [{"op": r.op, "src": r.src, "dst": r.dst, "content": r.content} for r in rows])
    if len(again) != len(rows):
        raise ActionError("승인한 뒤 폴더의 내용이 바뀌었습니다.")
    for row in rows:
        # 중간에 꺼져도 undo가 판단할 수 있도록 실행 전에 해시를 남긴다.
        row.status, row.sha256 = "applying", _expected_hash(root, row)
        record(row.seq, status=row.status, sha256=row.sha256)
        _run(root, row)
        row.status = "done"
        record(row.seq, status=row.status)


def _is_partial(root: Path, row: ActionRow) -> bool:
    """복사하거나 쓰다가 프로그램이 꺼져 앞부분만 남은 파일인지 확인한다."""
    if row.status != "applying" or row.op not in ("copy", "write"):
        return False
    with ((root / row.dst).open("rb") as made,
          (root / row.src).open("rb") if row.op == "copy" else io.BytesIO(row.content.encode("utf-8")) as source):
        while part := made.read(1024 * 1024):
            if source.read(len(part)) != part:
                return False
    return True


def _undo_one(root: Path, row: ActionRow, trash: Path) -> str:
    """되돌리고 빈 문자열을 반환한다. 되돌릴 수 없으면 이유를 반환한다."""
    dst, found = root / row.dst, _kind(root, row.dst)
    if row.status == "applying" and found == "none":
        return ""
    if row.op == "mkdir":
        if found != "dir":
            return "" if found == "none" else "폴더가 다른 것으로 바뀌었습니다"
        try:
            dst.rmdir()
        except OSError:
            return "폴더가 비어 있지 않습니다"
        return ""
    if found != "file":
        return "파일이 없거나 다른 것으로 바뀌었습니다"
    if _sha256(dst) != row.sha256 and not _is_partial(root, row):
        return "그 뒤에 내용이 바뀌었습니다"
    if row.op == "move":
        if _kind(root, row.src) != "none":
            return "원래 자리에 다른 파일이 있습니다"
        parent = row.src.rpartition("/")[0]
        if parent and _kind(root, parent) != "dir":
            return "원래 폴더가 없습니다"
        os.rename(dst, root / row.src)
        return ""
    trash.mkdir(parents=True, exist_ok=True)
    kept = trash / f"{row.seq:03d}-{dst.name}"
    if os.path.lexists(kept):
        return "보관 폴더에 같은 이름이 있습니다"
    shutil.move(dst, kept)
    return ""


def undo(root: Path, rows: list[ActionRow], trash: Path, record: Callable[..., None]) -> list[str]:
    root = root.resolve(strict=True)
    problems = []
    for row in reversed(rows):
        if row.status not in ("done", "applying"):
            continue
        try:
            problem = _undo_one(root, row, trash)
        except OSError as e:
            problem = e.strerror or type(e).__name__
        if problem:
            problems.append(f"{row.dst}: {problem}")
            continue
        row.status = "undone"
        record(row.seq, status="undone")
    return problems
