@echo off
rem (Re)create the private venv + install dependencies from requirements.txt (pystray, Pillow, Windows OCR)
cd /d "%~dp0"
set PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe
if not exist "%PY%" set PY=python
"%PY%" -m venv venv
"%~dp0venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
echo Done.
