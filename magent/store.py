"""의뢰, 단계, 호출, 파일 작업의 SQLite 기록."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY, text TEXT NOT NULL, options TEXT NOT NULL, status TEXT NOT NULL,
  visibility TEXT, kind TEXT, context TEXT, error TEXT NOT NULL, answers TEXT);
CREATE TABLE IF NOT EXISTS steps (
  request_id TEXT, idx INTEGER, goal TEXT, mode TEXT, status TEXT, result TEXT,
  reason TEXT, worker TEXT, data TEXT, PRIMARY KEY (request_id, idx));
CREATE TABLE IF NOT EXISTS calls (
  seq INTEGER PRIMARY KEY, request_id TEXT, step_index INTEGER, agent TEXT, purpose TEXT,
  ok INTEGER, seconds REAL, error TEXT, prompt TEXT, response TEXT, tools TEXT);
CREATE TABLE IF NOT EXISTS actions (
  request_id TEXT, seq INTEGER, op TEXT, src TEXT, dst TEXT, content TEXT,
  status TEXT, sha256 TEXT, PRIMARY KEY (request_id, seq));
"""


@dataclass(frozen=True)
class Options:
    private: bool = False
    files: tuple[str, ...] = ()
    dir: str | None = None


@dataclass
class Step:
    index: int
    goal: str
    mode: str
    status: str = "pending"
    result: str = ""
    reason: str = ""
    worker: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class Request:
    id: str
    text: str
    options: Options
    status: str
    visibility: str | None
    kind: str | None
    context: str | None
    error: str
    answers: list = field(default_factory=list)  # [질문, 답]의 목록

    @property
    def full_text(self) -> str:
        """에이전트에게 보여줄 의뢰. 사용자에게 물어 확인한 내용을 포함한다."""
        if not self.answers:
            return self.text
        lines = (f"- 질문: {q}\n  답: {a or '(답하지 않음. 합리적으로 정하고 무엇을 가정했는지 밝힌다.)'}"
                 for q, a in self.answers)
        return self.text + "\n\n[사용자에게 확인한 내용]\n" + "\n".join(lines)


@dataclass
class ActionRow:
    seq: int
    op: str
    src: str
    dst: str
    content: str = ""
    status: str = "planned"
    sha256: str = ""


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(calls)")}
        for name in ("prompt", "response", "tools"):  # 주고받은 내용을 저장하지 않던 때의 기록을 이어 쓴다
            if name not in columns:
                self.db.execute(f"ALTER TABLE calls ADD COLUMN {name} TEXT")
        if "answers" not in {row[1] for row in self.db.execute("PRAGMA table_info(requests)")}:
            self.db.execute("ALTER TABLE requests ADD COLUMN answers TEXT")

    def close(self) -> None:
        self.db.close()

    def create(self, text: str, options: Options) -> str:
        day = time.strftime("%Y%m%d")
        with self.db:
            last = self.db.execute("SELECT max(id) FROM requests WHERE id LIKE ?", (day + "-%",)).fetchone()[0]
            rid = f"{day}-{int(last[9:]) + 1 if last else 1:04d}"
            self.db.execute("INSERT INTO requests VALUES (?,?,?,'running',NULL,NULL,NULL,'',NULL)",
                            (rid, text, _dump(asdict(options))))
        return rid

    @staticmethod
    def _request(row) -> Request:
        o = json.loads(row[2])
        return Request(row[0], row[1], Options(o["private"], tuple(o["files"]), o["dir"]), *row[3:8],
                       json.loads(row[8] or "[]"))

    def get(self, rid: str) -> Request:
        row = self.db.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise KeyError(rid)
        return self._request(row)

    def list(self) -> list[Request]:
        return [self._request(r) for r in self.db.execute("SELECT * FROM requests ORDER BY id DESC")]

    def delete(self, rid: str) -> None:
        with self.db:
            for table in ("steps", "calls", "actions"):
                self.db.execute(f"DELETE FROM {table} WHERE request_id=?", (rid,))
            self.db.execute("DELETE FROM requests WHERE id=?", (rid,))

    def _set(self, table: str, where: str, keys: tuple, fields: dict) -> None:
        sets = ", ".join(f"{name}=?" for name in fields)
        with self.db:
            self.db.execute(f"UPDATE {table} SET {sets} WHERE {where}", (*fields.values(), *keys))

    def update(self, rid: str, **fields) -> None:
        if "answers" in fields:
            fields["answers"] = _dump(fields["answers"])
        self._set("requests", "id=?", (rid,), fields)

    def save_steps(self, rid: str, steps: list[Step]) -> None:
        with self.db:
            self.db.execute("DELETE FROM steps WHERE request_id=?", (rid,))
            self.db.executemany("INSERT INTO steps VALUES (?,?,?,?,?,?,?,?,?)", [
                (rid, s.index, s.goal, s.mode, s.status, s.result, s.reason, s.worker, _dump(s.data)) for s in steps])

    def steps(self, rid: str) -> list[Step]:
        rows = self.db.execute("SELECT idx,goal,mode,status,result,reason,worker,data FROM steps "
                               "WHERE request_id=? ORDER BY idx", (rid,))
        return [Step(*r[:7], json.loads(r[7])) for r in rows]

    def update_step(self, rid: str, step: Step) -> None:
        self._set("steps", "request_id=? AND idx=?", (rid, step.index), {
            "status": step.status, "result": step.result, "reason": step.reason,
            "worker": step.worker, "data": _dump(step.data)})

    def start_call(self, rid: str, step_index: int | None, agent: str, purpose: str, prompt: str) -> int:
        """에이전트를 부르기 직전에 기록한다. ok가 None이면 아직 답을 받지 못한 호출이다."""
        with self.db:
            return self.db.execute("INSERT INTO calls (request_id,step_index,agent,purpose,error,prompt) "
                                   "VALUES (?,?,?,?,'',?)", (rid, step_index, agent, purpose, prompt)).lastrowid

    def update_call(self, seq: int, **fields) -> None:
        if "tools" in fields:
            fields["tools"] = _dump(fields["tools"])
        self._set("calls", "seq=?", (seq,), fields)

    def calls(self, rid: str) -> list[dict]:
        """prompt가 None이면 내용을 저장하지 않던 때의 기록이다."""
        rows = self.db.execute("SELECT step_index,agent,purpose,ok,seconds,error,prompt,response,tools FROM calls "
                               "WHERE request_id=? ORDER BY seq", (rid,))
        return [{"step_index": r[0], "agent": r[1], "purpose": r[2], "ok": None if r[3] is None else bool(r[3]),
                 "seconds": r[4], "error": r[5], "prompt": r[6], "response": r[7],
                 "tools": json.loads(r[8] or "[]")} for r in rows]

    def save_actions(self, rid: str, rows: list[ActionRow]) -> None:
        with self.db:
            self.db.execute("DELETE FROM actions WHERE request_id=?", (rid,))
            self.db.executemany("INSERT INTO actions VALUES (?,?,?,?,?,?,?,?)", [
                (rid, a.seq, a.op, a.src, a.dst, a.content, a.status, a.sha256) for a in rows])

    def actions(self, rid: str) -> list[ActionRow]:
        rows = self.db.execute("SELECT seq,op,src,dst,content,status,sha256 FROM actions "
                               "WHERE request_id=? ORDER BY seq", (rid,))
        return [ActionRow(*r) for r in rows]

    def update_action(self, rid: str, seq: int, **fields) -> None:
        self._set("actions", "request_id=? AND seq=?", (rid, seq), fields)
