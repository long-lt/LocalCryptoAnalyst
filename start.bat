@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\uvicorn.exe" (
    call install.bat
    if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -m uvicorn lca.api:app --host 127.0.0.1 --port 8000
exit /b %errorlevel%
