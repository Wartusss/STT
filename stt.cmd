@echo off
setlocal
cd /d "%~dp0"
if /i "%~1"=="setup" goto setup
if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Run stt setup -FreshCUDA in a new project directory.
    exit /b 1
)
if /i "%~1"=="ui" goto ui
".venv\Scripts\python.exe" -X utf8 -u stt_cli.py %*
exit /b %errorlevel%
:setup
if "%~2"=="" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
    exit /b
)
if /i "%~2"=="-FreshCUDA" if "%~3"=="" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -FreshCUDA
    exit /b
)
echo Usage: stt setup [-FreshCUDA]
exit /b 2

:ui
".venv\Scripts\python.exe" -m pip install -r requirements-gui.txt
exit /b %errorlevel%
