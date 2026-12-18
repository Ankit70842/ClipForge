@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" clips.py %*
) else if exist "..\ClipFlow\.venv\Scripts\python.exe" (
  "..\ClipFlow\.venv\Scripts\python.exe" clips.py %*
) else (
  echo Create .venv and install requirements.txt first.
  exit /b 1
)
