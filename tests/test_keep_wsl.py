import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from magent import health, session
from magent.store import Store
from tests.fakes import FakeUI
from tests.test_health import CONFIG


class KeepWslTest(unittest.TestCase):
    def test_holds_a_process_and_ends_it(self):
        started = []
        real = subprocess.Popen

        def popen(argv, **kw):
            started.append((argv, real([sys.executable, "-c", "import sys; sys.stdin.read()"], **kw)))
            return started[0][1]
        with mock.patch.object(health.subprocess, "Popen", popen):
            with self.assertRaises(ValueError), health.keep_wsl("배포판"):
                self.assertIsNone(started[0][1].poll())
                raise ValueError
        self.assertEqual(started[0][0][:3], ["wsl.exe", "-d", "배포판"])
        self.assertIsNotNone(started[0][1].poll())

    def test_missing_wsl_does_not_break_the_request(self):
        with mock.patch.object(health.subprocess, "Popen", side_effect=OSError), health.keep_wsl("x"):
            pass

    def test_session_holds_wsl_until_it_closes(self):
        log = []

        @contextmanager
        def keep(distro):
            log.append(distro)
            yield
            log.append("끝")
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "m.db")
            self.addCleanup(store.close)
            with mock.patch.object(session, "keep_wsl", keep), mock.patch.object(session, "load_config", lambda: CONFIG):
                with session.open_session(store, FakeUI(), Path(tmp), lambda *a: []):
                    self.assertEqual(log, [CONFIG.distro])
                self.assertEqual(log, [CONFIG.distro, "끝"])
                with session.open_session(store, FakeUI(), Path(tmp), lambda *a: [], need_agents=False):
                    self.assertEqual(len(log), 2)
            store.close()


if __name__ == "__main__":
    unittest.main()
