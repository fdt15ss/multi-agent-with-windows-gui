@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run "uv sync" in %~dp0 first. 1>&2
  exit /b 1
)
set "PYTHONPATH=%~dp0"
set "PYTHONUTF8=1"
"%~dp0.venv\Scripts\python.exe" -m magent %*
