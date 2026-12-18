@echo off
cd /d "%~dp0"
call Clips.cmd worker --background
call Clips.cmd status
pause
