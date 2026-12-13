@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
"%~dp0.venv\Scripts\python.exe" -B "%~dp0launch_klevideo.py" %*
if errorlevel 1 pause
