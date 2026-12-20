@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
start "" "%~dp0runtime\pythonw.exe" -E -s -B -X utf8 -m app.main
if errorlevel 1 pause
