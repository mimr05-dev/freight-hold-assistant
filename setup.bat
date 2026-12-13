@echo off
rem One-time setup: environment, packages, secrets, data, demo users and the Nuxt screens. Run from an Anaconda Prompt.
cd /d "%~dp0"
call conda create -n freight python=3.11 -y
call conda activate freight
pip install -r requirements.txt
if not exist .env copy .env.example .env
set PYTHONPATH=src
python -m fha.cli init
echo.
echo Edit .env now (SOURCE_DIR, OPENAI_API_KEY), then press a key to build the data.
notepad .env
pause
python -m fha.cli ingest
python -m fha.cli index
python -m fha.cli seed-demo
cd web
call npm install
call npm run generate
cd ..
echo Setup done. Start the app with run.bat
pause
