@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================
echo   JG YouTube Comment Agent
echo ============================================
echo.

set "PY="
set "VPY="

rem --------------------------------------------------
rem 1. Find a working Python 3
rem --------------------------------------------------
where python >nul 2>nul
if not errorlevel 1 goto test_python

where py >nul 2>nul
if not errorlevel 1 goto test_py

goto no_python

:test_python
python -c "import sys" >nul 2>nul
if errorlevel 1 goto test_py
set "PY=python"
goto python_ready

:test_py
py -3 -c "import sys" >nul 2>nul
if errorlevel 1 goto no_python
set "PY=py -3"
goto python_ready

:no_python
echo [ERROR] Python 3 was not found on this computer.
echo.
echo   1. Install Python 3.10 or newer from
echo      https://www.python.org/downloads/
echo   2. During setup, check "Add python.exe to PATH".
echo   3. Close this window and double-click run.bat again.
echo.
pause
exit /b 1

:python_ready
echo Python found: %PY%
echo.

rem --------------------------------------------------
rem 2. Virtual environment
rem --------------------------------------------------
if exist ".venv\Scripts\python.exe" goto venv_ready

echo [1/4] Creating virtual environment .venv - first run only
%PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" goto venv_failed

:venv_ready
set "VPY=.venv\Scripts\python.exe"
"%VPY%" -c "import sys" >nul 2>nul
if errorlevel 1 goto venv_broken
echo.

rem --------------------------------------------------
rem 3. Python packages
rem --------------------------------------------------
echo [2/4] Checking packages - first run takes 1 to 3 minutes
"%VPY%" -c "import ast, fastapi, uvicorn, yaml, requests, yt_dlp, playwright, tzdata, PySide6.QtWebEngineWidgets" >nul 2>nul
if not errorlevel 1 goto deps_ready

echo       Installing packages. Please wait and keep this window open.
"%VPY%" -m pip install --upgrade pip >nul 2>nul
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 goto deps_failed
echo.

:deps_ready
echo.

rem --------------------------------------------------
rem 4. Config file
rem --------------------------------------------------
if exist "config.yaml" goto config_ready
if not exist "config.example.yaml" goto config_missing
copy "config.example.yaml" "config.yaml" >nul

:config_ready
echo [3/4] Config is ready.
echo.
echo [4/4] Starting the dashboard.
echo.
echo   - Comment Studio opens in a desktop window.
echo   - Keep this window open while you use the app.
echo   - Press Ctrl+C here to stop the app.
echo.
"%VPY%" desktop.py
if errorlevel 1 goto run_failed
goto finish

rem --------------------------------------------------
rem Handlers - never fall through into these
rem --------------------------------------------------
:config_missing
echo.
echo [ERROR] config.example.yaml is missing from this folder.
echo         Download the ZIP again and extract all files.
echo.
pause
exit /b 1

:venv_broken
echo.
echo [ERROR] The virtual environment .venv does not run.
echo         Delete the .venv folder in this folder, then run run.bat again.
echo.
pause
exit /b 1

:venv_failed
echo.
echo [ERROR] Could not create the virtual environment .venv
echo         Close other Python programs and run run.bat again.
echo.
pause
exit /b 1

:deps_failed
echo.
echo [ERROR] Package installation failed.
echo         Check your internet connection, then run run.bat again.
echo.
pause
exit /b 1

:run_failed
echo.
echo [ERROR] The dashboard stopped with an error. Read the message above.
echo.
pause
exit /b 1

:finish
echo.
echo The dashboard has stopped.
pause
exit /b 0
