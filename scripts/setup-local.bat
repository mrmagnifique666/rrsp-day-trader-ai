@echo off
setlocal
cd /d "%~dp0\.."
if not exist ".env" copy ".env.example" ".env" >nul
pushd frontend
call npm ci
if errorlevel 1 exit /b 1
call npm run build
if errorlevel 1 exit /b 1
popd
pushd backend
py -3.11 -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
popd
echo Setup complete. Review .env, then run scripts\start-local.bat
