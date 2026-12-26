"""바탕 화면에 magent 창을 여는 아이콘을 만든다."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = """
$ErrorActionPreference = 'Stop'
$path = Join-Path ([Environment]::GetFolderPath('Desktop')) 'magent.lnk'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($path)
if ((Test-Path -LiteralPath $path) -and $link.TargetPath -ne $env:MAGENT_EXE) { throw "$path already exists." }
$link.TargetPath = $env:MAGENT_EXE
$link.IconLocation = $env:MAGENT_ICON
$link.WorkingDirectory = $env:USERPROFILE
$link.Save()
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$path
"""

if __name__ == "__main__":
    exe = ROOT / ".venv" / "Scripts" / "magent-gui.exe"
    if not exe.exists():
        raise SystemExit("먼저 uv sync를 실행하세요.")
    env = os.environ | {"MAGENT_EXE": str(exe), "MAGENT_ICON": str(ROOT / "magent" / "magent.ico")}
    raise SystemExit(subprocess.run(["powershell", "-NoProfile", "-Command", SCRIPT], env=env).returncode)
