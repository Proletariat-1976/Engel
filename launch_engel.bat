@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "runtime=%~dp0.venv\Scripts\python.exe"
if not exist "%runtime%" (
  echo Run uv sync --frozen --no-install-project in the project root first.
  pause
  exit /b 1
)
"%runtime%" -E -s -B -X utf8 -m app.main %*
if errorlevel 1 (
  pause
  exit /b 1
)
