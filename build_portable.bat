@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PY="
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY=%~dp0.venv\Scripts\python.exe"
) else if defined ENGEL_VENV (
    if exist "%ENGEL_VENV%\Scripts\python.exe" set "PY=%ENGEL_VENV%\Scripts\python.exe"
)
if not defined PY (
    if exist "%~dp0..\Language Revolution Sandbox-Free\.venv\Scripts\python.exe" (
        set "PY=%~dp0..\Language Revolution Sandbox-Free\.venv\Scripts\python.exe"
    )
)
if not defined PY (
    echo Missing Python virtual environment. Run "uv sync" or see RUNTIME.md. 1>&2
    exit /b 1
)
"%PY%" -I -B -X utf8 "%~dp0packaging\build.py" %*
exit /b %errorlevel%
