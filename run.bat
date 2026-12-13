@echo off
rem Starts the Freight Hold Assistant on http://127.0.0.1:8000: the staff screens, API, Telegram poller, workers and reminders.
cd /d "%~dp0"
call conda activate freight
if not exist web\.output\public\index.html (
  echo Building the staff screens, first time only...
  cd web
  call npm install
  call npm run generate
  cd ..
)
set PYTHONPATH=src
python -m fha.cli serve
