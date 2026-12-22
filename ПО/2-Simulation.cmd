@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
  echo Missing local Python environment. See README.md
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 scripts\offline.py simulation
if errorlevel 1 pause
