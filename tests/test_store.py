import tempfile
import unittest
from pathlib import Path

from magent.store import ActionRow, Options, Step, Store


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "magent.db"
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())

    def test_ids_are_sequential_per_day(self):
        self.assertRegex(self.store.create("a", Options()), r"^\d{8}-0001$")
        self.assertRegex(self.store.create("b", Options()), r"^\d{8}-0002$")

    def test_new_request_defaults(self):
        r = self.store.get(self.store.create("의뢰", Options()))
        self.assertEqual((r.text, r.status, r.visibility, r.kind, r.context, r.error),
                         ("의뢰", "running", None, None, None, ""))

    def test_state_survives_reopen(self):
        options = Options(files=("D:\\a b\\메모.md",), dir="D:\\x")
        rid = self.store.create("a", options)
        steps = [Step(0, "목표", "text"), Step(1, "둘", "research", data={"claims": []})]
        rows = [ActionRow(0, "move", "a", "b"), ActionRow(1, "write", "", "c", "내용")]
        self.store.save_steps(rid, steps)
        self.store.save_actions(rid, rows)
        self.store.update(rid, visibility="private", kind="write", context="문맥")
        steps[0].status, steps[0].result = "done", "결과"
        self.store.update_step(rid, steps[0])
        self.store.update_action(rid, 0, status="done", sha256="abc")
        seq = self.store.start_call(rid, 0, "openclaw", "work", "지시")
        self.assertIsNone(self.store.calls(rid)[0]["ok"])
        self.store.update_call(seq, ok=False, seconds=1.5, error="오류", response="답", tools=[["web_search", "검색어"]])
        self.store.close()
        self.store = Store(self.path)
        request = self.store.get(rid)
        self.assertEqual((request.options, request.visibility, request.kind, request.context),
                         (options, "private", "write", "문맥"))
        self.assertEqual(self.store.steps(rid), steps)
        self.assertEqual([(a.status, a.sha256) for a in self.store.actions(rid)], [("done", "abc"), ("planned", "")])
        self.assertEqual(self.store.calls(rid), [{"step_index": 0, "agent": "openclaw", "purpose": "work",
                                                  "ok": False, "seconds": 1.5, "error": "오류", "prompt": "지시",
                                                  "response": "답", "tools": [["web_search", "검색어"]]}])

    def test_unknown_id_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.store.get("20000101-0001")

    def test_list_newest_first(self):
        a, b = self.store.create("a", Options()), self.store.create("b", Options())
        self.assertEqual([r.id for r in self.store.list()], [b, a])

    def test_old_database_is_upgraded(self):
        import sqlite3
        self.store.close()
        self.path.unlink()
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE calls (seq INTEGER PRIMARY KEY, request_id TEXT, step_index INTEGER, agent TEXT, "
                   "purpose TEXT, ok INTEGER, seconds REAL, error TEXT)")
        db.execute("INSERT INTO calls VALUES (1,'r',0,'hermes','work',1,2.0,'')")
        db.commit()
        db.close()
        Store(self.path).close()
        self.store = Store(self.path)
        call = self.store.calls("r")[0]
        self.assertEqual((call["ok"], call["prompt"], call["response"], call["tools"]), (True, None, None, []))

    def test_old_requests_have_no_answers(self):
        import sqlite3
        self.store.close()
        self.path.unlink()
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE requests (id TEXT PRIMARY KEY, text TEXT NOT NULL, options TEXT NOT NULL, "
                   "status TEXT NOT NULL, visibility TEXT, kind TEXT, context TEXT, error TEXT NOT NULL)")
        db.execute("""INSERT INTO requests VALUES ('r','의뢰','{"private":false,"files":[],"dir":null}','done',
                   'public','write','','')""")
        db.commit()
        db.close()
        self.store = Store(self.path)
        self.assertEqual((self.store.get("r").answers, self.store.get("r").full_text), ([], "의뢰"))
        self.store.update("r", answers=[["언제?", "내일"]])
        self.assertEqual(self.store.get("r").answers, [["언제?", "내일"]])
