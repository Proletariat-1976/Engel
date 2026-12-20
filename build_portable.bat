@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Run uv sync --frozen --no-install-project in the project root first. 1>&2
    exit /b 1
)
"%PY%" -I -B -X utf8 "%~dp0packaging\build.py" %*
exit /b %errorlevel%
