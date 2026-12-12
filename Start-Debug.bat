@echo off
rem Run PoE2 Companion with a console window (for debugging)
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" "%~dp0app\main.py"
pause
