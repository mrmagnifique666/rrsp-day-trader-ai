@echo off
setlocal
cd /d "%~dp0\..\backend"
if exist "..\.env" (
  py -3.11 -m uvicorn rrsp_ai.main:app --env-file ..\.env --host 127.0.0.1 --port 8000
) else (
  py -3.11 -m uvicorn rrsp_ai.main:app --host 127.0.0.1 --port 8000
)
