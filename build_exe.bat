@echo off
setlocal

rem Builds a standalone SignalOnTheTrain.exe. Run this once (and again after
rem pulling code changes); the result is a single file you can copy anywhere
rem and double-click - no separate Python install needed on the machine that
rem runs it.

cd /d "%~dp0backend"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found on PATH. Install Python 3.11+ from https://www.python.org/downloads/
    echo and make sure to check "Add python.exe to PATH" during setup, then re-run this file.
    pause
    exit /b 1
)

if not exist ".buildvenv" (
    echo Creating build environment...
    python -m venv .buildvenv
)

call .buildvenv\Scripts\activate.bat

echo Installing build dependencies (this needs internet - use normal Wi-Fi,
echo not the phone hotspot, for a faster and more reliable download)...
rem --timeout / --retries make the download wait patiently on a slow or flaky
rem connection instead of giving up (avoids "Read timed out" from pypi.org).
python -m pip install --quiet --upgrade --timeout 120 --retries 10 pip
python -m pip install --quiet --timeout 120 --retries 10 -r requirements.txt -r build-requirements.txt
if errorlevel 1 (
    echo.
    echo Failed to install dependencies. This is almost always a slow or dropped
    echo internet connection. Connect to normal Wi-Fi and just run this file again.
    pause
    exit /b 1
)

echo Building SignalOnTheTrain.exe ...
python -m PyInstaller --noconfirm --onefile --name SignalOnTheTrain ^
    --add-data "..\frontend;frontend" ^
    launcher.py
if errorlevel 1 (
    echo Build failed. See the error above.
    pause
    exit /b 1
)

echo.
echo Build complete: backend\dist\SignalOnTheTrain.exe
echo Copy that file anywhere and double-click it to run SignalOnTheTrain.
pause
