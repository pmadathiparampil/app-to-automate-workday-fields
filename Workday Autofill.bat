@echo off
cd /d "%~dp0"
py -3.14 -c "import PySide6, playwright" 2>nul
if errorlevel 1 (
  echo Setting up, one time only. This takes a minute...
  py -3.14 -m pip install -r requirements.txt
  py -3.14 -m playwright install chromium
)
start "" pyw -3.14 app.py
