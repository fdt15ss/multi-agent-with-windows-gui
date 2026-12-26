import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

EXE = Path(sys.executable).with_name("magent.exe")


class LauncherTest(unittest.TestCase):
    """실제 실행 파일을 거쳐도 인자가 그대로 전달되는지 확인한다."""

    def run_exe(self, *argv, cwd=None):
        with tempfile.TemporaryDirectory() as home:
            env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")} | {"USERPROFILE": home}
            return subprocess.run([EXE, *argv], capture_output=True, env=env, cwd=cwd, timeout=30)

    def test_options_after_a_multiline_request_survive(self):
        text = '첫 줄\n둘째 줄 "안녕 & echo INJECTED" %USERNAME%'
        done = self.run_exe(text, "--private", "--dir", r"Z:\없는 폴더\%USERNAME%")
        out = done.stdout.decode("utf-8")
        self.assertEqual(done.returncode, 2, out)
        self.assertIn(r"Z:\없는 폴더\%USERNAME%", out)

    def test_python_files_in_current_folder_are_not_run(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "httpx.py").write_text("print('PLANTED')", encoding="utf-8")
            done = self.run_exe("list", cwd=folder)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(b"PLANTED", done.stdout)
