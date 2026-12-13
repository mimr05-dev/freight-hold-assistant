@echo off
rem Rebuilds the staff screens after a change in web\. run.bat serves the result on http://127.0.0.1:8000.
cd /d "%~dp0web"
if not exist node_modules call npm install
npm run generate
