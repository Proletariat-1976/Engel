@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
set "runtime="
if defined ENGEL_VENV (
  if exist "%ENGEL_VENV%\Scripts\python.exe" set "runtime=%ENGEL_VENV%\Scripts\python.exe"
)
for %%I in ("%CD%") do if /i "%%~nxI"=="Language Revolution" if not defined runtime (
  if exist "%~dp0..\Language Revolution Sandbox-Free\.venv\Scripts\python.exe" set "runtime=%~dp0..\Language Revolution Sandbox-Free\.venv\Scripts\python.exe"
)
if not defined runtime (
  if exist "%~dp0.venv\Scripts\python.exe" set "runtime=%~dp0.venv\Scripts\python.exe"
)
if not defined runtime (
  echo Missing Python virtual environment. Run "uv sync" or see RUNTIME.md.
  pause
  exit /b 1
)
"%runtime%" -E -s -B -X utf8 -m app.main %*
if errorlevel 1 (
  pause
  exit /b 1
)
