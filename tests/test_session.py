import tempfile
import unittest
from pathlib import Path

from magent.cli import main
from magent.session import Busy, delete_requests, request_lock
from magent.store import Options, Store
from tests.fakes import FakeAgent, FakeUI
from tests.test_orchestrator import PASS, plan


class RequestLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = Store(self.dir / "magent.db")
        self.addCleanup(self.store.close)

    def delete(self, *rids):
        return delete_requests(self.store, rids, self.dir, self.dir / "results", lambda path: True)

    def cli(self, *argv, openclaw):
        self.ui = FakeUI()
        return main(list(argv), data_dir=self.dir, results_dir=self.dir / "results", ui=self.ui,
                    hermes=FakeAgent("hermes"), openclaw=openclaw, ready=lambda *a: [])

    def test_locks_are_per_request(self):
        with request_lock(self.dir, "20261227-0001"):
            with request_lock(self.dir, "20261227-0002"):
                pass
            with self.assertRaises(Busy), request_lock(self.dir, "20261227-0001"):
                pass
        with request_lock(self.dir, "20261227-0001"):
            pass

    def test_terminal_request_is_protected_while_it_works(self):
        agent = FakeAgent("openclaw", [plan("text"), "답", PASS])
        real, kept = agent.run, []

        def run(*a):
            rid = self.store.list()[0].id
            kept.append(self.delete(rid) == [rid])
            return real(*a)
        agent.run = run
        self.assertEqual(self.cli("의뢰", "--private", openclaw=agent), 0)
        self.assertTrue(kept and all(kept))
        rid = self.store.list()[0].id
        self.assertEqual((self.delete(rid), self.store.list()), ([], []))

    def test_resume_of_a_request_in_use_is_refused(self):
        rid = self.store.create("의뢰", Options(private=True))
        with request_lock(self.dir, rid):
            self.assertEqual(self.cli("resume", rid, openclaw=FakeAgent("openclaw")), 1)
        self.assertEqual(self.store.get(rid).status, "running")


if __name__ == "__main__":
    unittest.main()
